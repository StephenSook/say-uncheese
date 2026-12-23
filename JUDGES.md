# Say Uncheese

## 1 minute

- Watch [the film](https://www.youtube.com/watch?v=x0Yr8jOUaeA) (2:25).
- Open [/judge](https://say-uncheese-web.vercel.app/judge) without starting a visit.
- Jump to [The photo stopped](https://say-uncheese-web.vercel.app/judge#stopped), [It stays blocked](https://say-uncheese-web.vercel.app/judge#blocked) or [The cards came back](https://say-uncheese-web.vercel.app/judge#cards).

## 5 minutes

- Open the [live workshop](https://say-uncheese-web.vercel.app/). If someone else is visiting, use [/judge](https://say-uncheese-web.vercel.app/judge). In the film at 0:10.
- Draw a face and choose **Make cards**. In the film at 0:13.
- Choose **Allow** for each helper. In the film at 0:36.
- While a photo is still loading, press and hold **Hold to take it back**. In the film at 0:45.
- Choose **Open receipt**. Compare **Rebuilt clean** with **Already sent (demo)**. In the film at 1:18.

## 15 minutes

- Run these checks with Python 3.12. The self-tests use temporary examples.

  ```sh
  git clone https://github.com/StephenSook/say-uncheese.git
  cd say-uncheese
  python3 -I -B verify_evidence.py --selftest
  python3 -I -B eval/core_scene.py --selftest
  ```

- When [/judge](https://say-uncheese-web.vercel.app/judge) shows a saved run, run the last command under **Check it**. It checks the [raw files](docs/EVIDENCE.md#core-scene) offline.
- See where [OpenClaw](README.md#where-openclaw-does-the-work) and [OpenShell](README.md#who-does-each-part) do the work.

| Judging line | Where to look |
| --- | --- |
| Meaningful use of OpenShell | [Compare the download with and without the policy change](eval/run_cut_pair.py) |
| Creative security | [Check a request to restore access after take-back](services/guard/guard.py) |
| Practical usefulness | [Try taking a picture back before the cards go out](https://say-uncheese-web.vercel.app/) |
| The use of OpenClaw | [Read the helper's card instructions](openclaw/skills/make-card/SKILL.md) |
| Novelty, technical ingenuity, ambition | [Follow an unsent card through rebuilding and the release check](services/broker/rebuild.py) |
