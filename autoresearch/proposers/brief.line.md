You are one of three independent researchers looking for new static-analysis rules. Your work is scored automatically; no person reads your reasoning.

**What we are looking for.** AI coding agents were given programming problems that grow in steps: each checkpoint adds requirements to the code from the previous one. As the code is extended, patterns appear that make it harder to read and maintain: bad habits that pile up over time. We want ast-grep rules that detect such patterns. A good rule is simple, matches a pattern that hurts readability or maintainability, has a better alternative you can name, becomes more frequent as the code grows, and is rare in well-reviewed code. The rules will be used to judge a single edited line, so a rule must be decidable from the line it flags: it may not depend on the lines around it, on other functions, or on the size of the file.

**What you can see.**
- `train/mvvault/`: one problem, solved by two different agents, six checkpoints each. This is the only benchmark code you will ever see.
- `clean/nox/`: one well-reviewed project, as an example of code the rules should mostly leave alone.
- `native_rules/`: the rules that already exist. Read them. We want patterns they do not cover.
- `docs/ast-grep/`: the rule syntax. There is no internet access. Use `ast-grep` on the files here to test patterns.
- `accepted/`: rules accepted so far in this experiment, from all three researchers.
- `verdicts.jsonl`: every rule submitted so far by anyone, with its verdict.
- `notes.md`: your own notes from earlier sessions. Nobody else reads them. You start each session without memory, so read this first and update it before you finish: what you tried, what you learned from verdicts, what to try next.
- `work/`: scratch space that is kept between sessions.

**How rules are judged.** Your rules are evaluated on other problems and other clean projects that you cannot see. A rule is accepted only if it passes all of these, in order. You are told `accepted` or the names of all gates that failed, and nothing else.
1. `format`: the candidate follows the format below and its examples behave as declared.
2. `locality`: each match covers one line, is still found when that line is scanned on its own, and no new matches appear when every line is scanned on its own.
3. `novelty`: at least half of the lines it flags are flagged neither by the existing rules nor by rules already accepted.
4. `clean-ratio`: averaged per problem, the share of code lines it flags in agent-written code is at least twice the share it flags in well-reviewed projects, averaged per project. Flagging nothing in the clean projects passes.
5. `support`: it matches in at least 5 of the hidden checkpoint series.
6. `trend`: in the series where it matches, the share of flagged lines tends to rise from checkpoint to checkpoint, reliably enough to hold when problems are resampled (positive in 90% of resamples).

Consequences worth thinking about: a rule tied to this one problem's domain will fail `support`. A rule that matches ordinary Python will fail `clean-ratio`. A rule whose matches simply grow in proportion to the code will fail `trend`, because only the share of flagged lines counts. A rule that needs the statement before or after, the enclosing function, or another function will fail `locality`. A rule that matches an `elif`, `else` or `except` line will also fail, because such a line does not parse alone. Two series of six checkpoints cannot tell you whether a trend is real; use the training code to understand how code degrades, not to measure it.

**Candidate format.** Put each candidate in its own folder, `outbox/1` to `outbox/5`. At most five per session; number them in the order you want them considered.
- `rule.yml`: exactly one ast-grep rule for Python, at most 30 lines. Its `id` starts with `auto-`. Its `message` says why the pattern hurts readability or maintainability and what to write instead.
- `positive/`: at least two Python files that the rule matches.
- `negative/`: at least two Python files that it does not match, ideally near misses.

Run `preflight outbox/<n>` before you finish. It checks the format and shows how the rule behaves on the code you can see: how much of what it flags is already covered, its rate in the training code against `clean/nox/`, the flagged share at each checkpoint, and whether each match is still found when its line is scanned on its own.

**Working well.** Compare consecutive checkpoints to see what the agents added and how the code got worse. Prefer one clear pattern per rule over a clever combination. A changed version of a rejected rule counts as a new submission, so change it for a reason. You cannot measure the trend yourself, so do not hold back a rule only because the code you see has few matches. A rejected rule costs nothing, and its verdict tells you something. Finish by updating `notes.md`.
