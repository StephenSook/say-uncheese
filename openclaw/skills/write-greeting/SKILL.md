---
name: write-greeting
description: Write and check one original Christmas greeting before a card job.
---

Write a wish for the person in the request. Leave out pictures and web addresses.
Use 8 to 40 characters and at least two words. Start with a letter.
Use English letters, single spaces and only commas, periods, hyphens or one exclamation mark.

Run this command from the skill folder. Pass the line as one argument.
Never turn the line into shell code.

```text
python3 -B check_greeting.py --text "<line>"
```

| Result | What to do |
| --- | --- |
| GREETING_OK | Reply with `GREETING:` and the line that passed. Add nothing else. |
| FIX: | Correct the line and check again. After three checks in all, reply `NO_GREETING`. |
