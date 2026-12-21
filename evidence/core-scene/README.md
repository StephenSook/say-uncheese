# The official take-back test

One run goes through the live site like a visitor. Three OpenClaw helpers ask for a picture and get it. The picture is taken back while downloads are open. Then a control run does the same download without the new policy.

[`20261220T183704.521677Z`](20261220T183704.521677Z) is the run that passed. Check it with Python 3.12 and nothing else:

```sh
python3 -I -B eval/core_scene.py --verify evidence/core-scene/20261220T183704.521677Z
```

The photo is a drawing, and the recipients are made up. No card had gone out yet when the drawing was taken back. All six cards were rebuilt without it. The envelope and the tag never use it, so they stayed the same.

Two AI models, Codex and Gemini, then read the files of this run and answered 12 questions about it. Both said yes to all 12. They did the same with runs 18 and 19, and found proof that was missing.

## Every recorded run

The run above is number 20. The times are UTC, and the build is the commit that was live.

| # | Run | Build | Result | What went wrong |
| --- | --- | --- | --- | --- |
| 1 | 2026-12-19 08:01 | 2ae00fe | timeout | The workshop did not start. The cause was not in the log, so I added one |
| 2 | 2026-12-19 08:35 | beb3b83 | timeout | Two of my services used the same port |
| 3 | 2026-12-19 20:08 | 5c84127 | fail | The model provider answered with errors |
| 4 | 2026-12-19 20:12 | 5c84127 | fail | Trial with another model. The gateway reported an error |
| 5 | 2026-12-19 20:24 | 5c84127 | timeout | Rehearsal with a smaller model. Only one helper asked for the picture in time |
| 6 | 2026-12-19 20:40 | 5c84127 | timeout | Rehearsal. The model was too slow to finish the first turn |
| 7 | 2026-12-19 20:54 | 5c84127 | timeout | Rehearsal with another provider |
| 8 | 2026-12-20 07:19 | fb21ae6 | fail | My reader threw away OpenShell's refusal lines |
| 9 | 2026-12-20 07:56 | 82bbaed | fail | The take-back itself was complete. The comparison download had ended before the new policy loaded, so it proved nothing |
| 10 | 2026-12-20 08:39 | 79baf07 | fail | OpenShell said "loaded" a few ms before its version number changed |
| 11 | 2026-12-20 09:11 | 5b266b3 | fail | A download finished before the new policy arrived. The picture server now slows open downloads after a take-back |
| 12 | 2026-12-20 10:44 | df1d7cd | fail | One helper's turn went on for 10 minutes |
| 13 | 2026-12-20 11:39 | 02e6ad1 | fail | Two log lines 1 ms apart could not be told apart |
| 14 | 2026-12-20 12:31 | 7b509db | timeout | A helper never saw that its request was approved |
| 15 | 2026-12-20 13:22 | 578dd7e | fail | The take-back passed. In the control run, my own slowdown outlasted a time limit, so no card was handed in |
| 16 | 2026-12-20 13:53 | 357e5d6 | fail | OpenShell cut two downloads, but my reader could not match a late log line |
| 17 | 2026-12-20 16:34 | c41f7cd | fail | The server stopped the worker because it used too much memory |
| 18 | 2026-12-20 16:42 | c41f7cd | not counted | It passed my checker. Then two audits by other AI models found that I had not saved the fingerprint of the policy that was sent. My checker now refuses this run |
| 19 | 2026-12-20 17:30 | 8b8c82a | not counted | It passed my checker. The same two audits found that the files did not show which tool call of the helper had started the download. My checker now refuses this run too |
| 20 | 2026-12-20 18:37 | 2c7b029 | **pass** | |

One more run started at 2026-12-19 23:18 on fb21ae6. I stopped the script that was watching it, so I do not know its result.

Between runs 18 and 19 I changed three things: the fingerprint is saved, the checker asks for it, and the worker may use 8 GiB of memory, not 4. In run 19 its highest use was 3.9 GiB.

Between runs 19 and 20 I changed one thing: each download is saved with the tool call that started it, and the checker asks for that link.
