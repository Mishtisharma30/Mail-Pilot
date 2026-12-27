# MailPilot - AI Gmail Assistant

MailPilot connects to your Gmail inbox and uses an LLM to categorize your unread emails, summarize them and draft replies. I built it to stop spending my mornings sorting through LinkedIn, IEEE and newsletter mail.

**Live demo:** https://mailpilot-0cuy.onrender.com

A few things to know before you open it:
- It runs on Render's free tier, so the first load can take up to a minute while the server wakes up.
- The Google app is in testing mode, so only approved test users can sign in. Google will also show an "unverified app" warning, which is expected. Message me if you want to try it and I'll add your email.
- Nothing is stored on the server. Your Google login lives in your own browser cookie.

## Features

- Sign in with your Google account (OAuth 2.0)
- Sorts unread emails into LinkedIn, IEEE, ChatGPT, Jobs, Promotions, Spam, Newsletter or Other
- Short AI summary of any email
- AI-drafted reply you can copy and edit
- Archive or delete emails from the app, synced back to Gmail
- Refresh to re-fetch and re-classify the latest unread mail

## Screenshots

**Main view**

![Main view](Images/Working_Display.png)

**AI summary**

![AI summary](Images/AI_Summary.png)

**Draft reply**

![Draft reply](Images/Draft_Reply.png)

**Archive**

![Archive](Images/Archived.png)

**Delete**

![Delete](Images/Delete.png)

## How it works

1. You sign in with Google. The app gets a Gmail access token and keeps it in a signed session cookie.
2. The app fetches your latest unread emails (subject, sender and snippet) from the Gmail API.
3. Each email goes to a Groq-hosted LLM with a prompt that asks for one category name. If the answer isn't one of the eight categories, it becomes `Other`.
4. Summaries, replies, archive and delete each have their own Flask route that calls the Gmail API live.

## Tech stack

| Part | Technology |
|---|---|
| Backend | Python, Flask, gunicorn |
| Auth | Google OAuth 2.0 (web flow) |
| Email | Gmail API |
| AI | Groq API (`openai/gpt-oss-20b`) |
| Frontend | HTML, CSS, JavaScript |
| Testing and CI | pytest, GitHub Actions |
| Deployment | Docker, Render |

## Project structure

```text
app.py              Flask app: routes, OAuth, Gmail and AI calls
organiser.py        Older standalone script for bulk labelling (not used by the live app)
templates/          index.html (app) and login.html (sign-in page)
tests/              pytest tests with Gmail and Groq mocked
Images/             screenshots
Dockerfile          production image (gunicorn)
render.yaml         Render deployment config
.github/workflows/  CI: runs tests and builds the Docker image
```

## Run it locally

1. Clone the repo and install the dependencies:

   ```bash
   git clone https://github.com/Mishtisharma30/Mail-Pilot.git
   cd Mail-Pilot
   pip install -r requirements.txt
   ```

2. Get a free API key from [console.groq.com](https://console.groq.com).

3. In [Google Cloud Console](https://console.cloud.google.com), create a project, enable the **Gmail API**, set up the OAuth consent screen and add yourself as a test user. Then create an OAuth client of type **Web application** and add this redirect URI:

   ```text
   http://localhost:5000/oauth2callback
   ```

4. Create a `.env` file in the project root:

   ```env
   GROQ_API_KEY=your_groq_key
   GOOGLE_CLIENT_ID=your_client_id
   GOOGLE_CLIENT_SECRET=your_client_secret
   SECRET_KEY=any_long_random_string
   OAUTH_REDIRECT_URI=http://localhost:5000/oauth2callback
   OAUTHLIB_INSECURE_TRANSPORT=1
   ```

5. Start the app and open http://localhost:5000:

   ```bash
   python app.py
   ```

With Docker instead:

```bash
docker build -t mailpilot .
docker run --env-file .env -p 8000:8000 mailpilot
```

(For Docker, set `OAUTH_REDIRECT_URI` to `http://localhost:8000/oauth2callback` and add that URI in Google Cloud as well.)

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The tests mock Gmail and Groq, so they need no keys. GitHub Actions runs them on every push and also builds the Docker image.

## Deployment

The live app runs on Render using the `Dockerfile` and `render.yaml`. Secrets (Groq key, Google client ID and secret) are set as environment variables in the Render dashboard.

## Known limitations

- Only the latest 15 unread emails are fetched (`MAX_EMAILS`), with no pagination.
- Emails are classified one at a time with a short delay to stay inside Groq's free-tier rate limits, so a refresh takes a while.
- Nothing is cached, so every refresh re-processes everything.
- The categories are fixed.
- Summaries and replies use only the email snippet, not the full body.
- Replies can't be sent from the app. You copy them into Gmail.
- Google's testing mode limits sign-in to approved test users, and their login expires after 7 days.
