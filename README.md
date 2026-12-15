# PR Board

A local dashboard for your GitHub review queue and your own pull requests. The Python server reads review notes and serves the board on localhost.

Install PyYAML in your Python environment. The optional batch runner targets Linux/WSL and requires separate Claude review skills; adjust its checkout and notes paths before use.

Copy `config.example.json` to `config.json`. Set `repo`, `me`, the absolute `vault` path to a dedicated notes directory, and the GitHub logins in `tiers`. Authenticate GitHub CLI with access to that repo. Run `python3 prflow.py serve` and open the local URL it prints. The resume shortcut assumes a checkout under `~/Projects/project` and Claude Code.

Run `python3 -m unittest discover` for the Python tests. The shell integration test is separate. Machine-specific scheduled tasks, review prompts, logs and personal configuration are not part of this repository.
