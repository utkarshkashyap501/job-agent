#!/bin/zsh
# Saves ONE password you use for Workday job accounts in the macOS Keychain, so the helper can sign in for you.
# Workday accounts are per company: use this same password whenever you create one.
EMAIL=$(python3 -c "import json;print(json.load(open('$(dirname "$0")/profile.json'))['email'])")
read -s "PW?Workday password for $EMAIL (hidden): "; echo
security add-generic-password -U -a "$EMAIL" -s "Job Agent Workday" -w "$PW" && echo "Saved in Keychain as 'Job Agent Workday'."
unset PW
