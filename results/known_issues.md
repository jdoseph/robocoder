# Round-specific known issues (included in LEADERBOARD.md and docs/index.html)
- Gemini CLI agent was not run (board scope is claude only): `gemini` 0.73.0 is installed at `~/.npm-global/bin/gemini` but has no authentication configured on this host (exits with code 41: no `~/.gemini/settings.json` and none of `GEMINI_API_KEY`, `GOOGLE_API_KEY`, or `GOOGLE_GENAI_USE_VERTEXAI` are set).
