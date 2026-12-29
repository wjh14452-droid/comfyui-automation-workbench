param(
    [string]$DataDir,
    [int]$WorkbenchPort=59024,
    [ValidateSet('cpu','cuda')][string]$Desktop
)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
if($Desktop){
    $env:SUBTITLE_DEVICE=$Desktop
    $env:PYTHONHOME=$null
    $env:PYTHONPATH=$null
    $env:PYTHONNOUSERSITE='1'
    Push-Location -LiteralPath $root
    try{
        $tool=Join-Path $root 'addons\subtitles'
        $config=Join-Path $root 'tools\sttn-local.json'
        if(Test-Path -LiteralPath $config -PathType Leaf){
            $directory=(Get-Content -LiteralPath $config -Encoding UTF8 -Raw | ConvertFrom-Json).directory
            if($directory){
                $tool=if([IO.Path]::IsPathRooted($directory)){$directory}else{Join-Path $root $directory}
            }
        }
        $python=Join-Path $tool 'runtime\Scripts\python.exe'
        if(!(Test-Path -LiteralPath $python -PathType Leaf)){$python=Join-Path $tool 'runtime\python.exe'}
        if(!(Test-Path -LiteralPath $python -PathType Leaf)){throw '请先按照 README 安装去字幕组件。'}
        Set-Location -LiteralPath $tool
        & $python -I -B -X utf8 (Join-Path $root 'tools\sttn_desktop.py')
        if($LASTEXITCODE -ne 0){throw 'STTN 独立入口启动失败。'}
    }finally{Pop-Location}
    return
}
if(!$DataDir){throw '未指定工作台目录。'}
# The web service owns the two processes. No second launcher on a fixed port.
$base="http://127.0.0.1:$WorkbenchPort"
$data=[IO.Path]::GetFullPath($DataDir).TrimEnd('\')
for ($i=0;$i -lt 50;$i++){
    try{
        $sub=Invoke-RestMethod -Uri ($base+'/api/flow/subtitle-service') -TimeoutSec 2
        if($sub.url -match '^http://127\.0\.0\.1:\d{1,5}$'){
            $s=Invoke-RestMethod -Uri ($sub.url+'/health') -TimeoutSec 2
            if($s.scope -ieq $data -and $s.service -eq 'r52-subtitle-v1' -and $s.build_id -eq $sub.build_id -and $s.devices -contains 'cuda'){
                return $s
            }
        }
    }catch{}
    Start-Sleep -Milliseconds 250
}
throw '工作台还在连接去字幕服务。请稍后刷新，后台会自动重新连接。'
