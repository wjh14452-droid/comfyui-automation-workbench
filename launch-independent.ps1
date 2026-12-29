# Compatibility entry point for the existing R52 logon task.
param([int]$Port=59024,[switch]$NoBrowser,[string]$DataDir,[string]$PythonPath)
$ErrorActionPreference='Stop'
$homePath=if($DataDir){$DataDir}else{Join-Path $PSScriptRoot 'data'}
if(Test-Path -LiteralPath (Join-Path $homePath 'updates\maintenance.json')){return}
if(Test-Path -LiteralPath (Join-Path $homePath 'runtime\web-guard.pause')){return}
if(-not $DataDir -and -not (Test-Path -LiteralPath (Join-Path $homePath 'r52.sqlite3') -PathType Leaf)){throw '正式数据盘未就绪，未新建项目库。'}
& (Join-Path $PSScriptRoot 'launch.ps1') @PSBoundParameters
