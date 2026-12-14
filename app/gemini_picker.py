"""User-invoked Windows folder selection for the WSL-hosted MCP App."""
import base64
import json
from pathlib import Path
import subprocess


class PickerError(Exception):
    pass


SCRIPT = r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
@{picker_pid=$PID}|ConvertTo-Json -Compress
[Console]::Out.Flush()
Add-Type -AssemblyName System.Windows.Forms
$dialog=New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description='Select a local project folder for Gemini Direct'
$dialog.ShowNewFolderButton=$false
if(Test-Path -LiteralPath 'D:\github'){$dialog.SelectedPath='D:\github'}
try {
    if($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){
        @{cancelled=$false;path=$dialog.SelectedPath}|ConvertTo-Json -Compress
    } else {
        @{cancelled=$true}|ConvertTo-Json -Compress
    }
} finally {$dialog.Dispose()}
'''


def _output_lines(output):
    if isinstance(output, bytes):
        if len(output) > 32768:
            raise ValueError
        output = output.decode('utf-8')
    if not isinstance(output, str) or len(output) > 32768:
        raise ValueError
    return output.lstrip('\ufeff').splitlines()


def _picker_pid(line):
    value = json.loads(line)
    pid = value.get('picker_pid') if isinstance(value, dict) else None
    if type(pid) is not int or not 0 < pid <= 2147483647:
        raise ValueError
    return pid


def _cleanup_timed_out_picker(executable, encoded, output, runner):
    try:
        lines = _output_lines(output)
        pid = _picker_pid(lines[0])
        # Both inserted values are generated here: an integer and base64 ASCII.
        # Check the full picker command before terminating this Windows PID.
        cleanup = f'''
$ErrorActionPreference='Stop'
$pickerPid={pid}
$process=Get-CimInstance Win32_Process -Filter "ProcessId = $pickerPid"
if($process -and $process.CommandLine -and $process.CommandLine.Contains('{encoded}')){{
    Stop-Process -Id $pickerPid -Force
}}
'''
        command = base64.b64encode(cleanup.encode('utf-16le')).decode('ascii')
        runner([str(executable), '-NoProfile', '-EncodedCommand', command],
               capture_output=True, text=True, encoding='utf-8', timeout=10)
    except (subprocess.TimeoutExpired, OSError, ValueError, UnicodeError,
            AttributeError, IndexError):
        # Cleanup is bounded and best effort; retain the safe timeout message.
        pass


def pick_project_path(powershell_path=None, runner=subprocess.run):
    executable = Path(powershell_path or
        '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
    if not executable.is_file():
        return {'supported': False, 'cancelled': True}
    encoded = base64.b64encode(SCRIPT.encode('utf-16le')).decode('ascii')
    try:
        result = runner([str(executable), '-NoProfile', '-STA', '-EncodedCommand', encoded],
                        capture_output=True, text=True, encoding='utf-8', timeout=170)
        if result.returncode:
            raise ValueError
        lines = _output_lines(result.stdout)
        if len(lines) == 2:
            _picker_pid(lines[0])
        elif len(lines) != 1:
            raise ValueError
        value = json.loads(lines[-1])
        if not isinstance(value, dict) or not isinstance(value.get('cancelled'), bool):
            raise ValueError
        if value['cancelled']:
            return {'supported': True, 'cancelled': True}
        path = value.get('path')
        if not isinstance(path, str) or not path.strip() or len(path) > 4096 or '\0' in path:
            raise ValueError
        return {'supported': True, 'cancelled': False, 'path': path}
    except subprocess.TimeoutExpired as exc:
        _cleanup_timed_out_picker(executable, encoded, exc.output, runner)
        raise PickerError('文件夹选择已超时，请直接输入项目路径。') from None
    except (OSError, ValueError, UnicodeError, AttributeError):
        raise PickerError('无法打开 Windows 文件夹选择器，请直接输入项目路径。') from None
