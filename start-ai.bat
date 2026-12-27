@echo off
cd /d "%~dp0"
set /p LLM_API_KEY=Type or right-click to paste your Groq key, then press Enter: 
set LLM_BASE_URL=https://api.groq.com/openai/v1
set LLM_MODEL=openai/gpt-oss-120b
python -m pip install -q -r requirements.txt
echo Open http://localhost:8000  (close this window to stop)
start "" http://localhost:8000
python run.py
pause
