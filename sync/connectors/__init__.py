# One module per service. Each exposes desired_state(registry), plan(...),
# describe(action) and a client with current_state(...) / apply(action).
# Planned next: google.py (Google Groups via Admin SDK), wiki.py (Wiki.js groups),
# slack.py (channel membership; workspace invites stay manual on Slack Free).
