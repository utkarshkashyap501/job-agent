on run
	set res to (POSIX path of (path to me)) & "Contents/Resources/"
	set opts to {"🖥️  Open Job Agent (just what it needs)", "🟢  Start everything (adds Telegram bot, keep-awake, auto-restart)", "🔗  Open the dashboard (if it's already running)", "📊  Check status", "🔴  Stop Job Agent (turn everything off)", "🌐  Open n8n editor", "📖  Open README", "🛠️  Open setup guide", "📁  Open logs folder"}
	set c to choose from list opts with title "Job Agent" with prompt "Hi! What would you like to do?

• Open Job Agent: Docker, n8n, resume renderer and the dashboard only.
• Start everything: also Telegram, keeps the Mac awake and restarts anything that stops." default items {item 1 of opts} OK button name "Go" cancel button name "Close"
	if c is false then return
	set f to item 1 of c
	if f contains "just what it needs" then
		my runScript(res & "start.sh", "light")
	else if f contains "Start everything" then
		my runScript(res & "start.sh", "full")
	else if f contains "Open the dashboard" then
		try
			do shell script "curl -fs -m 5 http://127.0.0.1:8766/health >/dev/null"
			open location "http://localhost:8766"
		on error
			display dialog "The Job Agent isn't running yet. Open it with just what it needs?" buttons {"Cancel", "Open Job Agent"} default button 2 with title "Job Agent"
			my runScript(res & "start.sh", "light")
		end try
	else if f contains "Stop" then
		my runScript(res & "stop.sh", "")
	else if f contains "status" then
		my runScript(res & "status.sh", "")
	else if f contains "n8n" then
		open location "http://localhost:5678"
	else if f contains "README" then
		do shell script "open -e " & quoted form of (res & "README.md")
	else if f contains "setup" then
		do shell script "open -e " & quoted form of (res & "SETUP-GUIDE.md")
	else if f contains "logs" then
		do shell script "mkdir -p ~/Library/Logs/JobAgent && open ~/Library/Logs/JobAgent ~/job-hunter/logs"
	end if
end run

on runScript(p, arg)
	-- one window only: when Terminal isn't open yet, launching it creates an empty window, so the script runs in that one
	set cmd to "zsh " & quoted form of p & " " & arg
	set wasRunning to application "Terminal" is running
	tell application "Terminal"
		if wasRunning then
			do script cmd
		else
			launch
			repeat 50 times
				if (count of windows) > 0 then exit repeat
				delay 0.1
			end repeat
			if (count of windows) > 0 then
				do script cmd in window 1
			else
				do script cmd
			end if
		end if
		activate
	end tell
end runScript

