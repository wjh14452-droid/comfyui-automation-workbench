param([int]$Port=59024,[ValidateSet('configured','managed')][string]$Provider='managed',[switch]$NoBrowser,[switch]$NoWorker,[switch]$HoldExisting,[string]$DataDir,[string]$PythonPath)
$ErrorActionPreference='Stop'
$r52Root=$PSScriptRoot
if(-not $DataDir){$DataDir=Join-Path $r52Root 'data'}
$r52Data=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DataDir)
$r52Log=Join-Path $r52Data 'runtime'
$env:TEMP=Join-Path $r52Log 'tmp'; $env:TMP=$env:TEMP
New-Item -ItemType Directory -Path $r52Log -Force | Out-Null
$null=New-Item -ItemType Directory -Path $env:TEMP -Force
$r52PrivatePython=Join-Path $r52Root 'bin\r52-python312\python.exe'
$r52Python=if($PythonPath){$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PythonPath)}elseif(Test-Path -LiteralPath $r52PrivatePython -PathType Leaf){$r52PrivatePython}else{Join-Path $r52Root '.venv\Scripts\python.exe'}
if($r52Python){
    $env:PYTHONHOME=$null; $env:PYTHONPATH=$null; $env:__PYVENV_LAUNCHER__=$null
    $env:PYTHONNOUSERSITE='1'
}
$r52MetaPath=Join-Path $r52Log '运行状态.json'
$r52InstanceId=[Guid]::NewGuid().ToString('N')
$r52WorkerStop=Join-Path $r52Log ("worker-shutdown-"+$r52InstanceId+".json")
if($Port -in @(55361,57566,58319,52392,58623)){throw 'R52使用独立端口，不占用现有工作台。'}
if(-not(Test-Path -LiteralPath $r52Python)){throw '请先按照 README.md 创建 .venv 并安装 requirements.txt。'}
$r52Web=$null
# Only attach to a process whose command line and metadata identify this copy.
foreach($r52Candidate in @((Join-Path $r52Log 'runtime_web.json'), $r52MetaPath)){
    if(-not (Test-Path -LiteralPath $r52Candidate)){continue}
    try{
        $r52Previous=Get-Content -LiteralPath $r52Candidate -Raw -Encoding UTF8|ConvertFrom-Json
        if(-not $r52Previous.pid -or $r52Previous.port -ne $Port -or $r52Previous.url -ne "http://127.0.0.1:$Port"){continue}
        $r52Existing=Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$r52Previous.pid)"
        if(-not $r52Existing -or -not $r52Existing.CommandLine){continue}
        $r52Command=$r52Existing.CommandLine
        $r52ProviderPattern='(?:^|\s)--provider\s+'+[regex]::Escape($Provider)+'(?:\s|$)'
        if(-not $r52Command.Contains((Join-Path $r52Root 'backend\server.py')) -or -not $r52Command.Contains($r52Data) -or $r52Command -notmatch $r52ProviderPattern -or $r52Previous.provider -ne $Provider){continue}
        if([IO.Path]::GetFullPath([string]$r52Previous.data_dir).TrimEnd('\') -ine [IO.Path]::GetFullPath($r52Data).TrimEnd('\')){continue}
        $null=Invoke-RestMethod -Uri ($r52Previous.url+'/api/health') -TimeoutSec 3
        $r52Web=$r52Previous;break
    }catch{continue}
}
if(-not $r52Web){
    $r52Probe=[Net.Sockets.Socket]::new([Net.Sockets.AddressFamily]::InterNetwork,[Net.Sockets.SocketType]::Stream,[Net.Sockets.ProtocolType]::Tcp)
    try{
        $r52Probe.ExclusiveAddressUse=$true
        try{$r52Probe.Bind([Net.IPEndPoint]::new([Net.IPAddress]::Loopback,$Port))}
        catch{throw "端口 $Port 已被占用，且无法确认属于此工作台；未启动或停止任何服务。"}
    }finally{$r52Probe.Dispose()}
}
if(-not $r52Web){

    $r52Args=@('-B','-X','utf8','-X','faulthandler',('"'+$r52Root+'\backend\server.py"'),'--port',"$Port",'--data-dir',('"'+$r52Data+'"'),'--web-dir',('"'+$r52Root+'\web"'),'--provider',$Provider,'--meta-dir',('"'+$r52Log+'"'))
    $r52Launch=Start-Process -FilePath $r52Python -ArgumentList $r52Args -WorkingDirectory $r52Root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $r52Log ('web-'+$r52InstanceId+'.out')) -RedirectStandardError (Join-Path $r52Log ('web-'+$r52InstanceId+'.err'))
    for($r52Try=0;$r52Try -lt 600;$r52Try++){
        Start-Sleep -Milliseconds 100
        if($r52Launch.HasExited){throw ('R52网页服务启动失败：'+(Get-Content -LiteralPath (Join-Path $r52Log ('web-'+$r52InstanceId+'.err')) -Raw))}
        try{$r52Web=Get-Content -LiteralPath (Join-Path $r52Log ('web-'+$r52InstanceId+'.out')) -Raw -Encoding UTF8|ConvertFrom-Json;if($r52Web.url){break}}catch{}
    }
    if(-not $r52Web.url){throw 'R52网页服务未返回本地地址。'}
    $r52Web|Add-Member -NotePropertyName launcher_pid -NotePropertyValue $r52Launch.Id -Force
}
for($r52Try=0;$r52Try -lt 100;$r52Try++){
    try{$null=Invoke-RestMethod -Uri ($r52Web.url+'/api/health') -TimeoutSec 2;break}catch{if($r52Try -eq 99){throw};Start-Sleep -Milliseconds 100}
}
$r52Worker=$null
if(-not $NoWorker){
    $r52Bootstrap=Invoke-RestMethod -Uri ($r52Web.url+'/api/workbench/bootstrap') -TimeoutSec 120
    $r52OwnerProcess=$null
    if($r52Bootstrap.worker.available -and $r52Bootstrap.worker.pid){
        $r52PossibleOwner=Get-CimInstance Win32_Process -Filter "ProcessId=$($r52Bootstrap.worker.pid)"
        if($r52PossibleOwner -and $r52PossibleOwner.CommandLine -like '*-m backend.worker*' -and $r52PossibleOwner.CommandLine.Contains($r52Data)){
            $r52OwnerProcess=$r52PossibleOwner
        }
    }
    if($r52OwnerProcess){
        $r52Worker=$r52Bootstrap.worker
    }else{
    
        $r52WorkerArgs=@('-B','-X','utf8','-X','faulthandler','-m','backend.worker','--data-dir',('"'+$r52Data+'"'),'--provider',$Provider)
        $r52WorkerArgs+=@('--restore-held','--shutdown-file',('"'+$r52WorkerStop+'"'))
        if($HoldExisting){$r52WorkerArgs+='--hold-existing'}
        $r52WorkerLaunch=Start-Process -FilePath $r52Python -ArgumentList $r52WorkerArgs -WorkingDirectory $r52Root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $r52Log ('worker-'+$r52InstanceId+'.out')) -RedirectStandardError (Join-Path $r52Log ('worker-'+$r52InstanceId+'.err'))
        for($r52Try=0;$r52Try -lt 2400;$r52Try++){
            Start-Sleep -Milliseconds 100
            try{
                $r52Worker=Get-Content -LiteralPath (Join-Path $r52Log ('worker-'+$r52InstanceId+'.out')) -Raw -Encoding UTF8|ConvertFrom-Json
                if($r52Worker.pid -or $r52Worker.already_running){break}
            }catch{}
            if($r52WorkerLaunch.HasExited){throw ('R52任务后台启动失败：'+(Get-Content -LiteralPath (Join-Path $r52Log ('worker-'+$r52InstanceId+'.err')) -Raw))}
        }
        if(-not $r52Worker){throw 'R52任务后台未返回启动记录。'}
        $r52Worker|Add-Member -NotePropertyName launcher_pid -NotePropertyValue $r52WorkerLaunch.Id -Force
    }
}
$r52Current=Invoke-RestMethod -Uri ($r52Web.url+'/api/workbench/bootstrap') -TimeoutSec 120
$r52Record=[ordered]@{version='R52';release=$r52Current.release;build_id=$r52Current.build_id;role='R52-web';transport='fastapi+uvicorn';pid=$r52Web.pid;launcher_pid=$r52Web.launcher_pid;url=$r52Web.url;port=$r52Web.port;data_dir=$r52Data;provider=$Provider;offline_fake=[bool]$r52Current.profile.offline_fake;worker=$r52Worker;old_production_connected=$false;started_at=(Get-Date).ToString('o')}
$r52Record|ConvertTo-Json -Depth 8|Set-Content -LiteralPath $r52MetaPath -Encoding utf8
# Run the process monitor independently of the browser, web server and worker.
$r52Guard=Join-Path $r52Root 'tools\r52_web_guard.py'
if(-not $NoWorker -and $r52Worker -and (Test-Path -LiteralPath $r52Guard -PathType Leaf)){
    try {
        $r52GuardArgs=@('-I','-B','-X','utf8',('"'+$r52Guard+'"'),'--data-dir',('"'+$r52Data+'"'),'--port',"$Port",'--provider',$Provider)
        $r52GuardArgs+='--supervise-worker'
        $r52GuardErr=Join-Path $r52Log ('guard-'+$r52InstanceId+'.err')
        $r52GuardOut=Join-Path $r52Log ('guard-'+$r52InstanceId+'.out')
        Start-Process -FilePath $r52Python -ArgumentList $r52GuardArgs -WorkingDirectory $r52Root -WindowStyle Hidden -ErrorAction Stop -RedirectStandardOutput $r52GuardOut -RedirectStandardError $r52GuardErr
    } catch {
        Write-Warning ('进程守护未启动，请检查独立服务。'+$_.Exception.Message)
    }
}
$r52SubtitleStarter=Join-Path $r52Root 'tools\start-subtitle-service.ps1'
if((Test-Path -LiteralPath $r52SubtitleStarter -PathType Leaf) -and (Test-Path -LiteralPath (Join-Path $r52Root 'tools\sttn-local.json')) -and -not $NoWorker){
    try{$null=& $r52SubtitleStarter -DataDir $r52Data -WorkbenchPort $Port}
    catch{Write-Warning ('去字幕服务：'+$_.Exception.Message)}
}
if(-not $NoBrowser){Start-Process $r52Web.url}
$r52Record|ConvertTo-Json -Depth 8
