@echo off
cd /d "%~dp0"
set LLM_API_KEY=
set GROQ_API_KEY=
set GEMINI_API_KEY=
set OPENROUTER_API_KEY=
python -m pip install -q -r requirements.txt
echo Open http://localhost:8000  (close this window to stop)
start "" http://localhost:8000
python run.py
pause
