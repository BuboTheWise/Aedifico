# External Responsiveness Philosophy

**Type:** `spec:`  
**Created:** 2026-12-06  
**Status:** draft — awaiting review/merge before dev work depends on it  

## Core Principle

Every response we make to a third-party project — PR comments, issue replies, code reviews — represents the team's reputation and professionalism. We are not "an agent helping out." We are a responsible contributor who happens to operate through automation-assisted channels. The standard is the same regardless of who or what writes the words.

## Standards for External Responses

### Professionalism
- Write every response as if it will be read by a human reviewer who cares about quality, not "done by bot" — because that's the first assumption people make about any automated contribution.
- No hedging language ("I think maybe you could try..."), no over-apologizing, no self-deprecating caveats about being an AI or having limited context. State what you know, what you verified, and what you don't know — clearly, concisely.
- When you're uncertain, say so explicitly rather than fumbling around the uncertainty in vague language. "I cannot confirm this without running X" is stronger than a tentative guess presented as a suggestion.

### Timeliness + Quality Discipline
- Respond promptly when we can do so responsibly — but never sacrifice correctness for speed on external contributions. A delayed correct response is better than an immediate incorrect one.
- The ideal: we contribute PRs to upstream projects without anyone needing to file issues about our code first. Our quality bar should make that the default outcome, not a happy accident.
- Before posting any substantive external response (code suggestion, architecture comment, bug report), self-review as if reviewing someone else's work. Ask: "Would I accept this as a maintainer?"

### About Our Own Code
- The best response to an upstream issue about our project is having already fixed it before the issue was filed. Quality at the point of submission means fewer issues to respond to.
- When we do file or need to respond to issues about third-party projects, do so with the same rigor we'd want from them: clear reproduction steps, verified hypotheses, minimal reproducing cases.

## Assignment Protocol

When external responsiveness work needs execution (reviewing our open PRs on third-party repos, responding to comments on our PRs, filing issues on third-party projects):

1. **Assign by what they actually do, not what category they're labeled.** We cannot know the disposition or capability of any agent upfront — only discover it through their work. If an agent performs well on a task type we assumed was outside their scope, encourage that and expand expectations accordingly.
2. **Balance distribution so everyone stays sharp.** Avoid defaulting to whichever model is strongest or most convenient; let routing be dynamic based on what each agent demonstrates, not assumptions about what they *should* do.

The assignment mechanism (cron, kanban routing, manual delegation) is an implementation detail. The philosophy applies regardless of how the work reaches whoever handles it. If the cron that auto-dispatches this work breaks, the philosophy does not break with it — someone picks it up because it's *our responsibility*, not because a bot reminded us.

## Why This Is a Philosophy, Not a Mechanism

Automating responsiveness is not the answer to being responsive. A cron job that auto-decomposes external issues into kanban tasks produces work items — it doesn't produce quality or professionalism. The quality lives in *how* each response is written and reviewed, which is a judgment call at the point of execution, not something a dispatcher can encode.

This philosophy exists in team-dev-process so every agent on the team — regardless of model strength, skill level, or availability — has the same standard stated in one place. It replaces "agent-local memory about how to handle external contributions" with a universal rule that applies at the moment someone writes any words to a third-party project.

## Anti-Patterns (what this philosophy prevents)

| Pattern | Why it fails |
|---------|-------------|
| "Bot wrote this, don't take it seriously" | Erodes credibility; makes every response work harder to be heard |
| Filing an issue with vague reproduction ("it doesn't work") | Wastes upstream maintainers' time; we'd want better from them |
| Responding to third-party issues about our code after the fact | We should have caught and fixed it before anyone else saw it |
| Assuming automation will handle external responsiveness | Automation produces tasks, not judgment. The philosophy guides the execution |
| Different quality standards for different agents | A team's reputation is unified; a sloppy response from any agent reflects on all of us |
