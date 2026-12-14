# Steve-2.0
Steve: an AI-assisted patient-services assistant (prototype)

Steve is a conversational assistant for a primary care front desk. A patient can type or talk to him to give their name and date of birth, ask for a medication refill, schedule an appointment, and more. Steve answers in a natural human voice.

This is a prototype. It runs on simulated data and fictional patients. It is not production software, has not been clinically validated, and is not HIPAA-compliant. Do not enter real patient information.

Demo video: https://youtu.be/FszKyz-8_L8

How it works
Python state machines handle the predictable workflows (identity check, refill rules, scheduling), so the important logic is deterministic and testable.
An LLM (via the Groq API) handles open conversation and anything the workflows don't cover.
Voice (voice.py, a Flask blueprint):
Speech to text: Groq Whisper, with hints for provider and medication names and filters for hallucinated text.
Text to speech: Groq Orpheus, speaking every reply automatically.
Browser page (templates/index.html): records the patient's microphone, shows the conversation, and plays Steve's voice.
Project layout
File	Purpose
app.py	Flask app, chat route, conversation logic
voice.py	Voice routes: /voice/speak, /voice/transcribe, /voice/ping
templates/index.html	Chat page with live voice conversation
Sprint*.py	Workflow modules built sprint by sprint
Run it locally
Create and activate a virtual environment, then install the packages the project imports (at least flask, groq and python-dotenv). If you add a requirements.txt, list them there.
Create a file named .env next to app.py with your own Groq key(s). Never commit this file.
GROQ_API_KEY=your_key_here
GROQ_API_KEY_2=optional_second_key
Start the app:
python app.py
Open http://127.0.0.1:5000 and allow microphone access. Use headphones for the best results.

Optional settings (in .env): STEVE_VOICE_DEBUG=1 saves the last recording and the last spoken clips next to voice.py for troubleshooting (delete them afterward, since they contain audio), and STEVE_STT_MODEL changes the Whisper model.

Known limits
Groq's free tier has small limits on voice requests. When they are hit, the page says so and falls back to the browser's built-in voice.
Speech recognition can mishear short answers, numbers and names. Steve is meant to confirm important details; this is still being improved.
All back-end results (visit history, availability) are simulated.
Roadmap
Read-back confirmation for dates, dosages and phone numbers
Phone-number validation
A face for Steve (AI-generated, fictional)
Per-session conversation state
About

Built by Donald Buser, M.S. Healthcare Informatics. Author of Power BI for Health Care Analysts. Build Dashboards that improve patient outcomes (Amazon).

The patients, providers, medications and practice in this project are fictional examples for demonstration only. The portrait of Steve is AI-generated and depicts a fictional person.
