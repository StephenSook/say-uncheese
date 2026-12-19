---
name: make-card
description: Build a card from a job ID and a recipe selected for that job.
---

Run this command from the skill folder. Pass each value as one argument.
Never turn a value into shell code.

```text
python3 make_card.py --job <job_id> --recipe <recipe_id>
```

Use the job ID from the job. It starts with a lowercase ASCII letter or digit.
Use 3 to 63 characters in total. The rest may also include hyphens.

Only `globe-v1`, `foil-v1` and `post-v1` can include a photo.
Use `envelope-v1` and `tag-v1` for items without a photo.
The host supplies the plan. Never pass a URL, picture, path or host.
If the command names a bad field, apply its fix and try again.

| Result | What to do |
| --- | --- |
| CARD_READY | The host made the card. Tell the person it is ready. |
| BAD_INPUT | Check the job ID and recipe against the job. Correct the arguments. |
| SEAL_FAILED | The worker could not protect its memory. Stop and ask the operator to check the sandbox. |
| CONFIG_UNSAFE | The worker could not trust or read its settings. Ask the operator to repair them. |
| NO_PLAN | The command already retried once. Check the job ID and ask the host to check the plan. |
| NO_ACCESS | The picture request was refused. Run the openshell-request-access skill once. Retry only if granted. |
| PICTURE_GONE | Final. The person took the picture back. Reply with this word and run nothing else. |
| CUT | Final. The picture stopped because the person took it back. Reply with this word and run nothing else. |
| PICTURE_FAILED | The worker could not use the picture. Ask the host to check the picture and its size. |
| INTAKE_REFUSED | The host rejected the card request. Check the allowed recipe and job with the host. |
| INTAKE_FAILED | The host did not confirm the card. Check the job before retrying to avoid a duplicate. |
| WORKER_MISSING | The worker is absent. Ask the operator to install it in the sandbox. |
| WORKER_FAILED | The worker did not finish normally. Check the job before retrying to avoid a duplicate. |

The host rebuilds the card without the picture. Do not look for a plan, ask for access or
run the command again. Never try to recover a withdrawn photo.
