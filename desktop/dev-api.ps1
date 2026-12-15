# Runs the backend for frontend development on a COPY of the run-4 demo data (never the real data folder).
$env:CA_AI_DATA_DIR = "D:\ca-ai\runs\frontend-dev\data"
Set-Location "D:\ca-ai\repo"
& "D:\ca-ai\repo\.venv\Scripts\python.exe" -m ca_ai serve
