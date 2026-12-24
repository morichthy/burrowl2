# burrowl 安装与版本切换（Windows PowerShell 5.1 可用）。
#
#   <Root>\versions\<版本>\     每个版本一个完整目录，互不覆盖
#   <Root>\current.txt          当前版本号
#   <Root>\bin\burrowl.cmd          指向当前版本的启动器（加入用户 PATH）
#   <Root>\models\              共享模型（向量、重排）：与程序版本分开，升级程序时不复制也不删除。
#                                完整包（含 models\ 与 models-pack.json）安装时按文件核对 SHA256：
#                                已有且相同的不再复制，缺的或不同的才复制；包里没有的模型目录不动。
#                                只更新模型：解压模型包后 setup.cmd -ModelsOnly；不想动模型：-NoModels
#   开始菜单\burrowl 工作台.lnk  打开工作台（burrowl open：没在运行就先在后台启动）；-NoShortcut 不建。
#                                快捷方式只是一个文件，不写注册表
#
# Root（安装根目录）：-Root 指定 → 上次安装记下的用户环境变量 BURROWL_ROOT → %LOCALAPPDATA%\burrowl。
# 路径可含中文与空格。升级时不必再写 -Root，会装到上次的位置。
param(
    [string]$Root,
    [string]$Use,
    [switch]$List,
    [switch]$NoPath,
    [switch]$NoShortcut,
    [string]$Models,
    [switch]$NoModels,
    [switch]$ModelsOnly
)
$ErrorActionPreference = "Stop"
# 构建脚本通过管道读取输出；明确 UTF-8，避免 PowerShell 5.1 默认代码页把中文读坏。
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
if (-not $Root) { $Root = [Environment]::GetEnvironmentVariable("BURROWL_ROOT", "User") }
if (-not $Root) { $Root = Join-Path $env:LOCALAPPDATA "burrowl" }
$Root = [System.IO.Path]::GetFullPath($Root)
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$versions = Join-Path $Root "versions"
New-Item -ItemType Directory -Force -Path $versions | Out-Null

function Get-ContentHash([string]$Path) {
    # 使用 .NET，避免精简或宿主启动的 PowerShell 环境缺失 Get-FileHash 模块。
    # 以只读方式打开，允许其他进程共享读取；校验过程中绝不修改文件内容。
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open,
        [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    try { return [System.Convert]::ToBase64String($hasher.ComputeHash($stream)) }
    finally { $hasher.Dispose(); $stream.Dispose() }
}

function Get-HexHash([string]$Path) {
    return ([System.BitConverter]::ToString([System.Convert]::FromBase64String((Get-ContentHash $Path)))).Replace("-", "").ToLowerInvariant()
}

function Sync-Models([string]$Source) {
    # 按 models-pack.json 逐个文件核对：目标已有且 SHA256 相同的跳过；缺的或不同的先复制成 .part 再改名，
    # 复制后再核对一次。大模型没变时，升级只更新程序，不重复复制几百 MB。包里没有的目录不动。
    $manifestFile = Join-Path $Source "models-pack.json"
    if (-not (Test-Path -LiteralPath $manifestFile)) { throw "模型目录缺少 models-pack.json：$Source" }
    $pack = Get-Content -LiteralPath $manifestFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $target = Join-Path $Root "models"
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Write-Host "模型包 $($pack.pack) → $target"
    foreach ($model in $pack.models.PSObject.Properties) {
        $copied = 0; $kept = 0
        foreach ($entry in $model.Value.files.PSObject.Properties) {
            $rel = $entry.Name.Replace("/", "\")
            $want = $entry.Value
            $from = Join-Path (Join-Path $Source $model.Name) $rel
            $to = Join-Path (Join-Path $target $model.Name) $rel
            if (-not (Test-Path -LiteralPath $from -PathType Leaf)) { throw "模型包缺少文件：$($model.Name)\$rel" }
            if ((Test-Path -LiteralPath $to -PathType Leaf) -and
                ((Get-Item -LiteralPath $to).Length -eq (Get-Item -LiteralPath $from).Length) -and
                ((Get-HexHash $to) -eq $want)) { $kept += 1; continue }
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $to) | Out-Null
            $part = "$to.part"
            try {
                Copy-Item -LiteralPath $from -Destination $part -Force
                if ((Get-HexHash $part) -ne $want) { throw "复制后校验失败：$($model.Name)\$rel" }
                Move-Item -LiteralPath $part -Destination $to -Force
            } catch {
                Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
                throw "写入模型文件失败（$($model.Name)\$rel）：$($_.Exception.Message)。若该文件正被工作台或 MCP 服务占用，请先 burrowl stop 并关闭 AI 客户端后重试"
            }
            $copied += 1
        }
        Write-Host ("  {0}：复制 {1} 个文件，已是最新 {2} 个" -f $model.Name, $copied, $kept)
    }
    Copy-Item -LiteralPath $manifestFile -Destination (Join-Path $target "models-pack.json") -Force
}

function Write-Shim([string]$version) {
    $bin = Join-Path $Root "bin"
    New-Item -ItemType Directory -Force -Path $bin | Out-Null
    $target = Join-Path (Join-Path $versions $version) "burrowl.cmd"
    if (-not (Test-Path -LiteralPath $target)) { throw "版本 $version 未安装" }
    # current 是指向当前版本的目录联接：bin\burrowl.cmd 与 MCP 宿主配置都经它找到当前版本，切换版本无需改配置。
    $link = Join-Path $Root "current"
    $existingLink = Get-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue
    if ($null -ne $existingLink) {
        # current 必须是目录联接，真实目录不能当联接删除。非递归 Delete 只删除联接本身，
        # 全程使用同一套路径 API，不把计算出的路径交给另一种 shell 重新解释。
        if (-not ($existingLink.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw "current 路径不是目录联接，拒绝删除：$link"
        }
        [System.IO.Directory]::Delete($link)
    }
    New-Item -ItemType Junction -Path $link -Target (Join-Path $versions $version) | Out-Null
    # 从商店/MSIX 打包应用（如 Claude 桌面版）里启动时，写入 AppData 的文件会被重定向到该应用的私有目录，
    # 联接指向的真实路径并不存在；这样装出来的程序其他软件也看不到。及早失败并给出办法。
    if (-not (Test-Path -LiteralPath (Join-Path $link "burrowl.cmd"))) {
        throw "安装目录 $Root 被系统重定向（常见于从商店版应用中运行安装）。请改用 -Root 指定 AppData 以外的目录，如 setup.cmd -Root D:\software\burrowl"
    }
    # 只用相对的 ASCII 路径：cmd 按控制台代码页读取 .cmd，中文绝对路径会被读坏。
    $shim = "@echo off`r`ncall `"%~dp0..\current\burrowl.cmd`" %*`r`nexit /b %ERRORLEVEL%`r`n"
    [System.IO.File]::WriteAllText((Join-Path $bin "burrowl.cmd"), $shim, (New-Object System.Text.ASCIIEncoding))
    [System.IO.File]::WriteAllText((Join-Path $Root "current.txt"), $version)
    if (-not $NoPath) {
        $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
        if (-not (($userPath -split ";") -contains $bin)) {
            [Environment]::SetEnvironmentVariable("Path", (($userPath.TrimEnd(";") + ";" + $bin).TrimStart(";")), "User")
            Write-Host "已把 $bin 加入用户 PATH（新开的终端生效）"
        }
    }
    if (-not $NoPath) { [Environment]::SetEnvironmentVariable("BURROWL_ROOT", $Root, "User") }  # 下次升级的默认位置
    Write-Host "安装根目录：$Root"
    Write-Host "当前版本：$version"
    # 同一版本号可以重复构建；提交和时间用于区分“旧安装包”和“新源码生成的包”。
    # 从 current 读取，显示实际切换到的内容，而不是安装脚本所在目录的内容。
    $buildInfoFile = Join-Path $link "BUILD_INFO.json"
    if (Test-Path -LiteralPath $buildInfoFile) {
        $buildInfo = Get-Content -LiteralPath $buildInfoFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $commit = if ($buildInfo.git_commit) { $buildInfo.git_commit } else { "未知（构建时无 Git 信息）" }
        $dirty = if ($null -eq $buildInfo.git_dirty) { "未知" } elseif ($buildInfo.git_dirty) { "有未提交修改" } else { "无未提交修改" }
        Write-Host "构建提交：$commit；$dirty"
        Write-Host "构建时间（UTC）：$($buildInfo.built_at)"
    } else {
        Write-Host "此安装包未提供 BUILD_INFO.json，无法判断同版本的构建来源。"
    }
    # 切换版本后刷新所有登记过的 Skill 目录（只替换用户没改过的文件）；MCP 配置经 current 联接自动生效
    & (Join-Path $link "burrowl.cmd") upgrade
    if ($LASTEXITCODE -ne 0) { throw "刷新 Skill 失败" }
}

if ($List) {
    $current = if (Test-Path (Join-Path $Root "current.txt")) { Get-Content (Join-Path $Root "current.txt") } else { "" }
    Get-ChildItem -LiteralPath $versions -Directory | ForEach-Object {
        $mark = if ($_.Name -eq $current) { "*" } else { " " }
        Write-Host "$mark $($_.Name)"
    }
    exit 0
}

if ($ModelsOnly) {
    $source = if ($Models) { $Models } else { Join-Path $here "models" }
    Sync-Models ([System.IO.Path]::GetFullPath($source))
    Write-Host "模型已更新。已在运行的工作台和 MCP 服务需要重启后才会读到新模型。"
    exit 0
}

if ($Use) {
    Write-Shim $Use
    Write-Host "版本切换完成。请重启 burrowl 工作台和 AI 客户端的 MCP 服务，再在浏览器按 Ctrl+F5 刷新。"
    exit 0
}

Write-Host "安装来源：$here"
$version = (Get-Content -LiteralPath (Join-Path $here "VERSION") -Raw).Trim()
$dest = Join-Path $versions $version
if ((Resolve-Path -LiteralPath $here).Path -ne $dest) {
    # 同版本重装时就地同步，不先删除：正在运行的 MCP 服务会锁住 python 的 DLL，先删会删到一半失败。
    # robocopy 按大小和时间判断是否复制，不比较内容。两次完整构建的运行时字节相同，
    # 时间却可能不同；直接 /MIR 会尝试覆盖被占用的 DLL，导致更新失败。
    # 只对“大小相同、时间不同”的已有文件核对 SHA256；相同才对齐目标时间，让 /MIR 跳过。
    # 不改源包或目标内容；真正变化的占用文件仍由复制步骤报错，要求关闭相关服务。
    if (Test-Path -LiteralPath $dest) { Write-Host "版本 $version 已存在，同步更新文件" } else { Write-Host "安装到 $dest" }
    $identicalLockedFiles = @()
    if (Test-Path -LiteralPath $dest) {
        $sourcePrefix = $here.TrimEnd([char]'\') + '\'
        $alignedCount = 0
        # models 从复制中排除，也从核对中排除；避免遍历和哈希大型共享模型。
        $sourceFiles = foreach ($item in Get-ChildItem -LiteralPath $here -Force) {
            if ($item.PSIsContainer) {
                if ($item.Name -ne "models") { Get-ChildItem -LiteralPath $item.FullName -Recurse -File -Force }
            } else { $item }
        }
        foreach ($sourceFile in $sourceFiles) {
            $relative = $sourceFile.FullName.Substring($sourcePrefix.Length)
            $targetPath = Join-Path $dest $relative
            $targetFile = Get-Item -LiteralPath $targetPath -Force -ErrorAction SilentlyContinue
            if (($null -eq $targetFile) -or $targetFile.PSIsContainer -or
                ($sourceFile.Length -ne $targetFile.Length) -or
                ($sourceFile.LastWriteTimeUtc -eq $targetFile.LastWriteTimeUtc)) { continue }
            $sourceHash = Get-ContentHash $sourceFile.FullName
            $targetHash = Get-ContentHash $targetPath
            if ($sourceHash -eq $targetHash) {
                try { [System.IO.File]::SetLastWriteTimeUtc($targetPath, $sourceFile.LastWriteTimeUtc) }
                catch {
                    # 严格的跨进程只读占用也可能禁止改时间；只有哈希完全相同的文件才精确排除复制。
                    # 用完整源路径，避免按文件名排除另一个目录里真正变化的同名文件。
                    $identicalLockedFiles += $sourceFile.FullName
                    continue
                }
                $alignedCount += 1
            }
        }
        Write-Host "已按 SHA256 核对并对齐 $alignedCount 个相同内容文件的时间。"
    }
    $excludeArgs = @()
    if ($identicalLockedFiles.Count -gt 0) {
        $excludeArgs = @("/XF") + $identicalLockedFiles
        # 正常同内容文件已对齐时间；仅极少数严格占用者进入命令行，避免超出 Windows 参数上限。
        if (($excludeArgs -join ' ').Length -gt 25000) {
            throw "相同内容但严格占用的文件过多。请关闭使用 burrowl 的工作台或 AI 客户端后重试。"
        }
        Write-Host "已按 SHA256 确认并跳过 $($identicalLockedFiles.Count) 个相同内容的占用文件。"
    }
    # /MIR 保留原先的更新与清理语义；内容变化时正常复制，包中已删除的文件正常清理。
    robocopy $here $dest /MIR /XD (Join-Path $here "models") /R:0 /W:0 /NFL /NDL /NJH /NJS /NP @excludeArgs | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "复制到 $dest 失败：有文件正被占用。关闭正在使用 burrowl 的 AI 客户端（其 MCP 服务）后重试"
    }
}

if (-not $NoModels) {
    $modelSource = if ($Models) { $Models } else { Join-Path $here "models" }
    if (Test-Path -LiteralPath (Join-Path $modelSource "models-pack.json")) {
        Sync-Models ([System.IO.Path]::GetFullPath($modelSource))
    } elseif ($Models) {
        throw "指定的模型目录没有 models-pack.json：$Models"
    } else {
        $installedModels = Join-Path $Root "models"
        if (Get-ChildItem -LiteralPath $installedModels -Directory -ErrorAction SilentlyContinue) {
            Write-Host "本安装包不含模型：保留 $installedModels 里已有的模型。"
        } else {
            Write-Host "还没有安装模型（向量检索与重排要用）：下载模型包 burrowl-models-<编号>-win64.zip，解压后运行 setup.cmd -ModelsOnly。下载位置见 README 的 安装离线包。"
        }
    }
}
Write-Shim $version
if (-not $NoShortcut) {
    # 开始菜单快捷方式（R21 D-15）：指向 bin\burrowl.cmd open，最小化运行，命令行窗口一闪即关；工作台在后台运行
    $programs = [Environment]::GetFolderPath("Programs")
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut((Join-Path $programs "burrowl 工作台.lnk"))
    $link.TargetPath = Join-Path (Join-Path $Root "bin") "burrowl.cmd"
    $link.Arguments = "open"
    $link.WorkingDirectory = $Root
    $link.WindowStyle = 7
    $icon = Join-Path $dest "burrowl.ico"
    if (Test-Path -LiteralPath $icon) { $link.IconLocation = "$icon,0" }
    $link.Description = "打开 burrowl 工作台（没在运行时先在后台启动）"
    $link.Save()
    Write-Host "已在开始菜单建立快捷方式“burrowl 工作台”（-NoShortcut 可不建）"
}
& (Join-Path $dest "burrowl.cmd") version
if ($LASTEXITCODE -ne 0) { throw "安装后自检失败" }
Write-Host "安装完成。首次使用：burrowl init <新的数据目录>（不能用旧版数据目录），然后 burrowl start 或从开始菜单打开“burrowl 工作台”。"
Write-Host ""
Write-Host "接入 AI 客户端（任何支持 MCP 的 agent）：把下面这段话复制给你的 AI，它会查清自己支持什么，经你同意后登记 MCP、装 Skill、写说明文件、配钩子。"
Write-Host "------------------------------------------------------------"
& (Join-Path (Join-Path $Root "bin") "burrowl.cmd") agent-setup --prompt
Write-Host "------------------------------------------------------------"
Write-Host "AI 不能运行命令时：自己运行 burrowl agent-setup --guide，把输出贴给它。想自己动手见 README 的“接入 AI 客户端”。"
Write-Host ""
Write-Host "2.1 不能打开 2.0 的数据目录：请用 burrowl init 新建数据目录。"
# 文件同步不会替换已被 Python 进程加载的模块，也不会自动重启服务。
# 只明确告知用户后续步骤，不终止用户正在进行的阅读或其他工作。
Write-Host "更新已有安装：在工作台首页点“重启服务”（或运行 burrowl restart），并重启 AI 客户端的 MCP 服务，再在浏览器按 Ctrl+F5 刷新。"
