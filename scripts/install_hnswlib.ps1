param()
$python = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
& $python "$PSScriptRoot\install_hnswlib.py"
