$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$profile=Join-Path $env:TEMP ('gemini-direct-browser-'+[Guid]::NewGuid().ToString('N'))
$process=$null;$ws=$null;$script:seq=0;$viewportWidth=1280;$viewportHeight=900
Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Diagnostics;
using System.Runtime.InteropServices;
public static class OwnedChrome {
 [StructLayout(LayoutKind.Sequential)] struct Limits { public long PerProcess,PerJob; public uint Flags; public UIntPtr Min,Max; public uint Active; public UIntPtr Affinity; public uint Priority,Scheduling; }
 [StructLayout(LayoutKind.Sequential)] struct Io { public ulong ReadOps,WriteOps,OtherOps,ReadBytes,WriteBytes,OtherBytes; }
 [StructLayout(LayoutKind.Sequential)] struct Extended { public Limits Basic; public Io IO; public UIntPtr ProcessMemory,JobMemory,PeakProcess,PeakJob; }
 [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)] struct Startup { public uint cb; public string reserved,desktop,title; public uint x,y,xsize,ysize,xchars,ychars,fill,flags; public ushort show,reserved2; public IntPtr reservedPtr,input,output,error; }
 [StructLayout(LayoutKind.Sequential)] struct ProcessInfo { public IntPtr process,thread; public uint pid,tid; }
 [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern IntPtr CreateJobObject(IntPtr a,string name);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool SetInformationJobObject(IntPtr job,int type,IntPtr data,uint length);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool AssignProcessToJobObject(IntPtr job,IntPtr process);
 [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern bool CreateProcess(string app,StringBuilder command,IntPtr pa,IntPtr ta,bool inherit,uint flags,IntPtr env,string directory,ref Startup startup,out ProcessInfo info);
 [DllImport("kernel32.dll")] static extern uint ResumeThread(IntPtr thread);
 [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr process,uint exitCode);
 [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
 static IntPtr job;
 public static Process Start(string executable,string arguments) {
  job=CreateJobObject(IntPtr.Zero,null);
  if(job==IntPtr.Zero)throw new Exception("Could not create owned Chrome process job");
  var limits=new Extended();limits.Basic.Flags=0x2000; // KILL_ON_JOB_CLOSE
  int size=Marshal.SizeOf(limits);IntPtr buffer=Marshal.AllocHGlobal(size);
  try { Marshal.StructureToPtr(limits,buffer,false);if(!SetInformationJobObject(job,9,buffer,(uint)size))throw new Exception("Could not configure Chrome process job"); }
  finally {Marshal.FreeHGlobal(buffer);}
  var startup=new Startup();startup.cb=(uint)Marshal.SizeOf(startup);ProcessInfo info;
  if(!CreateProcess(executable,new StringBuilder("\""+executable+"\" "+arguments),IntPtr.Zero,IntPtr.Zero,false,0x08000004,IntPtr.Zero,null,ref startup,out info))throw new Exception("Could not launch owned Chrome process");
  try {
   if(!AssignProcessToJobObject(job,info.process)){TerminateProcess(info.process,1);throw new Exception("Could not isolate Chrome process tree");}
   var process=Process.GetProcessById((int)info.pid);
   if(ResumeThread(info.thread)==0xffffffff){TerminateProcess(info.process,1);throw new Exception("Could not start Chrome process thread");}
   return process;
  } finally {CloseHandle(info.thread);CloseHandle(info.process);}
 }
 public static void Close(){if(job!=IntPtr.Zero){CloseHandle(job);job=IntPtr.Zero;}}
}
'@
function Cdp($method,$parameters) {
 $script:seq++;$id=$script:seq
 $message=@{id=$id;method=$method;params=$parameters}|ConvertTo-Json -Depth 30 -Compress
 $bytes=[Text.Encoding]::UTF8.GetBytes($message)
 $cts=New-Object Threading.CancellationTokenSource(15000)
 try {
  $ws.SendAsync([ArraySegment[byte]]::new($bytes),[Net.WebSockets.WebSocketMessageType]::Text,$true,$cts.Token).GetAwaiter().GetResult() | Out-Null
  while($true) {
   $stream=New-Object IO.MemoryStream
   do {
    $buffer=New-Object byte[] 65536
    $r=$ws.ReceiveAsync([ArraySegment[byte]]::new($buffer),$cts.Token).GetAwaiter().GetResult()
    if($r.MessageType -eq [Net.WebSockets.WebSocketMessageType]::Close){throw 'Chrome connection closed'}
    $stream.Write($buffer,0,$r.Count)
    if($stream.Length -gt 2097152){throw 'Chrome response exceeds limit'}
   }while(!$r.EndOfMessage)
   $response=[Text.Encoding]::UTF8.GetString($stream.ToArray())|ConvertFrom-Json
   $stream.Dispose()
   if($response.method -eq 'Page.javascriptDialogOpening'){throw 'Page opened a JavaScript dialog; reopen the isolated browser to continue'}
   if($response.id -eq $id){if($response.error){throw $response.error.message};return $response.result}
  }
 } finally {$cts.Dispose()}
}
function Eval($expression) {
 $r=Cdp 'Runtime.evaluate' @{expression=$expression;returnByValue=$true;awaitPromise=$true}
 if($r.exceptionDetails){throw 'Page operation rejected (stale element, restricted target, or navigation)'}
 return $r.result.value
}
function ValidateFocus($editable) {
 $result='true';if($editable){$result='e.matches("input,textarea,[contenteditable=true]")&&!e.disabled&&!e.readOnly'}
 return (Eval ('(()=>{const e=document.activeElement;if(!e||!e.isConnected||e.matches("input[type=password],input[type=email]")||/password|email|credential|login|sign.?in|account/i.test([e.type,e.name,e.id,e.autocomplete,e.getAttribute("aria-label"),e.getAttribute("href"),e.closest("form")?.getAttribute("action"),e.matches("a,button,[role=button]")?e.innerText:""].join(" ")))throw Error();const h=e.closest("a")?.href;if(h&&(!/^https?:/.test(h)||new URL(h).username||new URL(h).password))throw Error();return '+$result+'})()'))
}
try {
 $chrome=@((Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'),(Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'),(Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe'))|Where-Object {Test-Path -LiteralPath $_}|Select-Object -First 1
 if(!$chrome){throw 'Install Windows Google Chrome to use the conversation browser'}
 New-Item -ItemType Directory -Path $profile|Out-Null
 $start=New-Object Diagnostics.ProcessStartInfo
 $start.FileName=$chrome;$start.Arguments='--headless=new --disable-gpu --no-first-run --no-default-browser-check --remote-debugging-port=0 --remote-debugging-address=127.0.0.1 --window-size=1280,900 --user-data-dir="'+$profile+'" about:blank'
 $start.UseShellExecute=$false;$start.CreateNoWindow=$true
 $process=[OwnedChrome]::Start($start.FileName,$start.Arguments)
 $portFile=Join-Path $profile 'DevToolsActivePort'
 $deadline=[DateTime]::UtcNow.AddSeconds(12)
 while(!(Test-Path $portFile)){if([DateTime]::UtcNow -gt $deadline){throw 'Chrome startup timed out'};Start-Sleep -Milliseconds 100}
 $port=(Get-Content $portFile)[0]
 $targets=Invoke-RestMethod -Uri ('http://127.0.0.1:'+$port+'/json/list') -TimeoutSec 5
 $target=$targets|Where-Object {$_.type -eq 'page'}|Select-Object -First 1
 $ws=New-Object Net.WebSockets.ClientWebSocket
 $cts=New-Object Threading.CancellationTokenSource(5000)
 $ws.ConnectAsync([Uri]$target.webSocketDebuggerUrl,$cts.Token).GetAwaiter().GetResult()|Out-Null;$cts.Dispose()
 Cdp 'Page.enable' @{}|Out-Null
 Cdp 'Emulation.setDeviceMetricsOverride' @{width=1280;height=900;deviceScaleFactor=1;mobile=$false}|Out-Null
 while($null -ne ($line=[Console]::ReadLine())) {
  try {
   $q=$line|ConvertFrom-Json
   if($q.action -in 'open','resize' -and $null -ne $q.width){
    $viewportWidth=$q.width;$viewportHeight=$q.height
    Cdp 'Emulation.setDeviceMetricsOverride' @{width=$viewportWidth;height=$viewportHeight;deviceScaleFactor=1;mobile=$false}|Out-Null
   }
   switch($q.action){
    'resize' {}
    'open' {$nav=Cdp 'Page.navigate' @{url=$q.url};if($nav.errorText){throw ('Navigation failed: '+$nav.errorText)}}
    'reload' {Cdp 'Page.reload' @{}|Out-Null}
    {$_ -in 'back','forward'} {
     $history=Cdp 'Page.getNavigationHistory' @{}
     $index=$history.currentIndex;if($q.action -eq 'back'){$index--}else{$index++}
     if($index -ge 0 -and $index -lt $history.entries.Count){Cdp 'Page.navigateToHistoryEntry' @{entryId=$history.entries[$index].id}|Out-Null}
    }
    'input' {if(ValidateFocus $true){Cdp 'Input.insertText' @{text=$q.text}|Out-Null}}
    'key' {
     ValidateFocus $false|Out-Null
     $codes=@{Enter=13;Tab=9;Backspace=8;Delete=46;Escape=27;ArrowLeft=37;ArrowRight=39;ArrowUp=38;ArrowDown=40;Home=36;End=35;PageUp=33;PageDown=34}
     if(!$codes.ContainsKey($q.key)){throw 'Unsupported key'}
     $modifiers=0;if($q.shift){$modifiers=8}
     $key=@{key=$q.key;windowsVirtualKeyCode=$codes[$q.key];nativeVirtualKeyCode=$codes[$q.key];modifiers=$modifiers}
     $key.type='keyDown';Cdp 'Input.dispatchKeyEvent' $key|Out-Null
     $key.type='keyUp';Cdp 'Input.dispatchKeyEvent' $key|Out-Null
    }
    'scroll' {$delta=600;if($q.direction -eq 'up'){$delta=-600};Eval ('window.scrollBy(0,'+$delta+')')|Out-Null}
    'click' {
     if($q.element_id){
      $eid=$q.element_id|ConvertTo-Json -Compress
      Eval ('(()=>{const e=window.__gdb?.nodes['+$eid+'];if(!e||!e.isConnected)throw Error();if(e.matches("input[type=password],input[type=email]")||/login|sign.?in|account|password|credential/i.test(e.innerText+" "+e.getAttribute("href")))throw Error();const h=e.closest("a")?.href;if(h&&(!/^https?:/.test(h)||new URL(h).username||new URL(h).password))throw Error();e.click()})()')|Out-Null
     }else{
      Eval ('(()=>{const e=document.elementFromPoint('+($q.x|ConvertTo-Json)+','+($q.y|ConvertTo-Json)+');if(!e||e.matches("input[type=password],input[type=email]")||/login|sign.?in|account|password|credential/i.test(e.innerText+" "+(e.closest("a,button,[role=button]")?.innerText||"")+" "+e.closest("a")?.href))throw Error();const h=e.closest("a")?.href;if(h&&(!/^https?:/.test(h)||new URL(h).username||new URL(h).password))throw Error()})()')|Out-Null
      Cdp 'Input.dispatchMouseEvent' @{type='mousePressed';x=$q.x;y=$q.y;button='left';clickCount=1}|Out-Null
      Cdp 'Input.dispatchMouseEvent' @{type='mouseReleased';x=$q.x;y=$q.y;button='left';clickCount=1}|Out-Null
     }
    }
    'type' {
     $eid=$q.element_id|ConvertTo-Json -Compress;$text=$q.text|ConvertTo-Json -Compress
     Eval ('(()=>{const e=window.__gdb?.nodes['+$eid+'];if(!e||!e.isConnected||!e.matches("input,textarea,[contenteditable=true]")||/password|email|credential|login|account/i.test([e.type,e.name,e.id,e.autocomplete,e.getAttribute("aria-label")].join(" ")))throw Error();e.focus();if(e.isContentEditable)e.textContent='+$text+';else{const s=Object.getOwnPropertyDescriptor(e instanceof HTMLTextAreaElement?HTMLTextAreaElement.prototype:HTMLInputElement.prototype,"value").set;s.call(e,'+$text+')};e.dispatchEvent(new Event("input",{bubbles:true}));e.dispatchEvent(new Event("change",{bubbles:true}))})()')|Out-Null
    }
    'read' {}
    'screenshot' {}
    default {throw 'Unsupported action'}
   }
   if($q.action -ne 'screenshot'){
    $deadline=[DateTime]::UtcNow.AddSeconds(4)
    do {Start-Sleep -Milliseconds 100;$ready=Eval 'document.readyState'}while($ready -ne 'complete' -and [DateTime]::UtcNow -lt $deadline)
   }
   if($q.action -in 'screenshot','input','key','resize'){
    $snapshot=Eval '({url:location.href.slice(0,4096),title:document.title.slice(0,512)})'
   }else{
    $token=[Guid]::NewGuid().ToString('N')
    $snapshot=Eval ('(()=>{if(location.href!=="about:blank"&&!/^https?:/.test(location.href))throw Error();const token="'+$token+'";const nodes={};const elements=[];const links=[];for(const e of document.querySelectorAll("a,button,input,textarea,select,[role=button],[contenteditable=true]")){if(elements.length>=150)break;const r=e.getBoundingClientRect();if(!r.width||!r.height)continue;const id=token+":"+elements.length;nodes[id]=e;const text=(e.innerText||e.getAttribute("aria-label")||e.getAttribute("placeholder")||"").slice(0,300);elements.push({id,tag:e.tagName.toLowerCase(),text,type:e.type||""});if(e.tagName==="A"&&/^https?:/.test(e.href))links.push({id,text,url:e.href.slice(0,4096)})}window.__gdb={nodes};return {url:location.href.slice(0,4096),title:document.title.slice(0,512),text:document.body.innerText.slice(0,24000),elements,links}})()')
   }
   $history=Cdp 'Page.getNavigationHistory' @{}
   $snapshot|Add-Member can_go_back ($history.currentIndex -gt 0)
   $snapshot|Add-Member can_go_forward ($history.currentIndex -lt ($history.entries.Count-1))
   $shot=Cdp 'Page.captureScreenshot' @{format='jpeg';quality=55;captureBeyondViewport=$false}
   if($shot.data.Length -le 1000000){$snapshot|Add-Member screenshot @{mime='image/jpeg';data=$shot.data;width=$viewportWidth;height=$viewportHeight}}
   $snapshot|ConvertTo-Json -Depth 10 -Compress|ForEach-Object {[Console]::WriteLine($_)}
  }catch {[Console]::WriteLine((@{error=$_.Exception.Message}|ConvertTo-Json -Compress))}
 }
}catch {[Console]::WriteLine((@{error=$_.Exception.Message}|ConvertTo-Json -Compress))}
finally {
 try {
  try {if($ws){$ws.Dispose()}} finally {
   try {[OwnedChrome]::Close()} finally {
    if($process){try {$process.WaitForExit(3000)|Out-Null} finally {$process.Dispose()}}
   }
  }
 } catch {
  [Console]::WriteLine((@{cleanup_error='Owned browser process cleanup failed'}|ConvertTo-Json -Compress))
 } finally {
  # Only the unique profile created by this daemon is ever removed.
  for($attempt=0;$attempt -lt 8;$attempt++) {
   if(!(Test-Path -LiteralPath $profile)){break}
   try {Remove-Item -LiteralPath $profile -Recurse -Force -ErrorAction Stop} catch {}
   if(Test-Path -LiteralPath $profile){Start-Sleep -Milliseconds 250}
  }
  if(Test-Path -LiteralPath $profile){
   [Console]::WriteLine((@{cleanup_error='Owned temporary browser profile could not be removed; close Windows processes holding that isolated profile and remove it manually'}|ConvertTo-Json -Compress))
  }
 }
}
