# Google Sheet structure

Create one Google Sheet with these tabs. Row 1 holds the column headers exactly as written; n8n matches on them.

| Tab | Columns |
|---|---|
| Hunt Config | Type, Value |
| Job Hunt | Id, Key, Found, Updated, Source, Company, Role, Location, Link, Apply Type, Score, Verdict, Gaps, Status, Note, Payload |
| Agent Inbox | Key, Date, Company, Role, Location, Link, Fit Score, Verdict, Matched, Gaps, Notes, Status |
| Master | S.No., Date, Company, Job Title, Location, Source, HR Name, Contact, Budget, Status, Next Update, Notes |
| Bot Pending | Key, ChatId, Payload, Updated |
| Bot Guests | ChatId, Username, Name, FullName, Language, FirstSeen, LastSeen, Status, Resume, ResumeFile, ResumeFileId, ResumeSource, AwaitingResume, LastJD, Links, TotalChecks, UsageCount, UsageDate, Updated |
| Guest Checks | Date, ChatId, Username, Name, Company, Role, Fit Score, Verdict |

## Hunt Config rows

`Type` is one of: `role`, `exclude`, `location`, `query`, `search`, `greenhouse`, `lever`, `ashby`, or `setting:<name>`.

| Type | Value (example) |
|---|---|
| role | product manager |
| role | business analyst |
| exclude | intern |
| location | bengaluru |
| location | remote |
| query | product owner saas |
| greenhouse | examplecompany |
| setting:min_score | 70 |
| setting:max_cards | 10 |
| setting:max_scored | 40 |
| setting:lookback_days | 2 |
