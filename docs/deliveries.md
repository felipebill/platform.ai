# Agent deliveries

You write an issue, and an agent reads it and opens a pull request with the proposed change. A person reviews the pull request before it is merged.

| Issue | Pull request | Delivery | Runs | Cost | Help from a person |
|---|---|---|---|---|---|
| [#22](https://github.com/felipebill/platform.ai/issues/22) | [#25](https://github.com/felipebill/platform.ai/pull/25) | Usage section in the README | 1 | US$ 0.0369 | None |
| [#26](https://github.com/felipebill/platform.ai/issues/26) | [#59](https://github.com/felipebill/platform.ai/pull/59) | Titles that follow Conventional Commits | 2 | US$ 0.1941 | Pointed out a formatting error found by the CI |
| [#29](https://github.com/felipebill/platform.ai/issues/29) | [#62](https://github.com/felipebill/platform.ai/pull/62) | Reader of the YAML definitions | 1 | US$ 0.1002 | None |
| [#30](https://github.com/felipebill/platform.ai/issues/30) | [#63](https://github.com/felipebill/platform.ai/pull/63) | Coding agent moved to YAML | 2 | US$ 0.4960 | Asked for missing tests and a lint correction, and corrected one wrong test |
| [#32](https://github.com/felipebill/platform.ai/issues/32) | [#78](https://github.com/felipebill/platform.ai/pull/78) | The `docs-writer` agent | 2 | US$ 0.1753 | Asked for two corrections in the review |
| [#79](https://github.com/felipebill/platform.ai/issues/79) | [#80](https://github.com/felipebill/platform.ai/pull/80) | This page, by `docs-writer` | 2 | US$ 0.0689 | Asked to undo a change that the issue did not ask for |
| [#39](https://github.com/felipebill/platform.ai/issues/39) | [#93](https://github.com/felipebill/platform.ai/pull/93) | The `reviewer` agent | 2 | US$ 0.1425 | Pointed out a line that was too long, and asked for higher limits |
| [#64](https://github.com/felipebill/platform.ai/issues/64) | [#106](https://github.com/felipebill/platform.ai/pull/106) | Diagram of the graph, drawn from the code | 1 | US$ 0.1620 | Continued the run after a lost connection |
| [#112](https://github.com/felipebill/platform.ai/issues/112) | [#113](https://github.com/felipebill/platform.ai/pull/113) | Tool and file in each line of the log | 1 | US$ 0.4778 | Approved the plan |
| [#44](https://github.com/felipebill/platform.ai/issues/44) | [#118](https://github.com/felipebill/platform.ai/pull/118) | The common format of the requests | 1 | US$ 0.1926 | Approved the plan |
| [#130](https://github.com/felipebill/platform.ai/issues/130) | [#132](https://github.com/felipebill/platform.ai/pull/132) | Event services shown as working in the README | 1 | US$ 0.0914 | None |
| [#131](https://github.com/felipebill/platform.ai/issues/131) | [#133](https://github.com/felipebill/platform.ai/pull/133) | The option `--version` | 1 | US$ 0.1711 | None |
| [#143](https://github.com/felipebill/platform.ai/issues/143) | [#145](https://github.com/felipebill/platform.ai/pull/145) | The option `status --state` | 1 | US$ 0.3978 | None |
| [#144](https://github.com/felipebill/platform.ai/issues/144) | [#187](https://github.com/felipebill/platform.ai/pull/187) | The option `writes --last` | 2 | US$ 0.6330 | Cancelled the first run, and approved the plan |
| [#195](https://github.com/felipebill/platform.ai/issues/195) | [#198](https://github.com/felipebill/platform.ai/pull/198) | The option `failed --last` | 1 | US$ 0.3573 | Approved the plan, replaced the key of the provider and continued the run |
| [#211](https://github.com/felipebill/platform.ai/issues/211) | [#212](https://github.com/felipebill/platform.ai/pull/212) | The option `log --step`, only its tests and documentation | 1 | US$ 0.3298 | Asked Claude Code to write the missing code, in the same pull request |

Total: 16 deliveries, 22 runs and US$ 4.03.

## The first delivery made by more than one agent

Since v0.4.0, another agent reviews each change before the pull request is opened. [#113](https://github.com/felipebill/platform.ai/pull/113) was the first one, and it also started with a plan:

| Step | Agent | Cost | Result |
|---|---|---|---|
| Plan | `planner` | US$ 0.0802 | Approved by a person on the issue |
| Change | `coder` | US$ 0.1388 | 3 files |
| Review 1 | `reviewer` | US$ 0.0948 | Two different paths could look the same in the log |
| Correction | `coder` | US$ 0.0753 | Corrected, with a test |
| Review 2 | `reviewer` | US$ 0.0887 | Approved |

The person asked for no change in the pull request. The two reviews were 38% of the cost.

## The first deliveries started by an event

In v0.5.0 a person only added the label `agent`, and two workers did the rest at the same time. [#130](https://github.com/felipebill/platform.ai/issues/130) was an issue on GitHub. [#131](https://github.com/felipebill/platform.ai/issues/131) started as a ticket in Jira, and the App copied it.

| | #130, from GitHub | #131, from Jira |
|---|---|---|
| Issue ready to pull request | 1 min 32 s | 1 min 8 s |
| Cost of `coder` | US$ 0.0530 | US$ 0.0832 |
| Cost of `reviewer` | US$ 0.0385 | US$ 0.0879 |
| Rounds of review | 1 | 1 |
| Input tokens | 51,071 | 115,680 |
| Input tokens from the cache | 40% | 48% |

- An issue is ready when it has the label. For #131, that is when the App created the copy.
- The source looks for new requests every 60 seconds, and that wait is part of the time of #130.
- The review was 48% of the cost of both.
- The ticket in Jira received the link to the issue, and then the link to the pull request.

## The first run that was cancelled

For v0.6.0, two workers started two issues at the same time. A person cancelled one of the runs, and the other went on to its pull request:

| | [#143](https://github.com/felipebill/platform.ai/issues/143), delivered | [#144](https://github.com/felipebill/platform.ai/issues/144), cancelled |
|---|---|---|
| Label to the end | 3 min 13 s | About 1 min |
| Calls of `coder` | 9, for US$ 0.2155 | 5, for US$ 0.1243 |
| Calls of `reviewer` | 10, for US$ 0.1823 | None |
| Rounds of review | 2 | None |
| Written to GitHub | The pull request | Only two comments on the issue |

- Each agent had its own key, and the two keys spent US$ 0.5221 in the gateway, the same as the two runs.
- That comparison found a mistake. The comment about the cancelled run said US$ 0.0738, because it was written before the last call ended. [#146](https://github.com/felipebill/platform.ai/pull/146) corrects it.
- In #143, the reviewer found that the total included tasks that were not shown. The coder corrected it, with a test.

## The first plan approved in the browser

The issue that was cancelled for v0.6.0 was delivered in v0.7.0, by [#187](https://github.com/felipebill/platform.ai/pull/187). A person read its plan and approved it on the page Approvals, and the run went on by itself:

| Step | Agent | Cost | Result |
|---|---|---|---|
| Plan | `planner` | US$ 0.0483 | Approved in the browser, about 40 seconds after it was ready |
| Change | `coder` | US$ 0.1390 | 3 files |
| Review 1 | `reviewer` | US$ 0.0954 | A very large number passed the check and failed in the database |
| Correction | `coder` | US$ 0.1008 | Corrected, with a test |
| Review 2 | `reviewer` | US$ 0.1253 | Approved |

From the approval to the pull request, it took 2 min 24 s. The two reviews were 43% of the cost.

## The first run continued from the browser

During the run of [#195](https://github.com/felipebill/platform.ai/issues/195), the key of OpenAI stopped working. The plan and the code were already saved, and the first review had started:

| Moment | What happened |
|---|---|
| Attempts 1 to 3 | The provider refused the key in the step `review`. The worker gave up and commented on the issue |
| About 4 minutes later | A person replaced the key and continued the run from its page, with 3 new attempts |
| New attempt 1 | The gateway was still starting, so the worker waited 30 seconds |
| New attempt 2 | The review approved the change, and [#198](https://github.com/felipebill/platform.ai/pull/198) was opened |

- **The plan and the code did not run again.** Their 10 calls, for US$ 0.2138, were used as they were.
- **Only the interrupted review started over.** Its 2 calls of before cost US$ 0.0189, 5% of the run.
- From the click to the pull request, it took 1 min 30 s.

## The first delivery without its code

[#211](https://github.com/felipebill/platform.ai/issues/211) asked for a new option in the terminal, and was the test of v0.8.0. The run ended and opened [#212](https://github.com/felipebill/platform.ai/pull/212), but the option was not there:

- **The file was too large.** An agent reads files of up to 60,000 bytes, and `cli.py` had passed that on the same day. The coder wrote the tests and the documentation, and said that it could not read the code.
- **The reviewer noticed it.** The pull request started with a warning and the open problem, so nobody had to find it.
- **A person asked for the rest.** Claude Code added the option in a second commit, and the tests of the agent passed without a change.
- **To avoid it**, [#213](https://github.com/felipebill/platform.ai/pull/213) splits the file, and adds a test that fails when a file is too large for the agents.

From the label to the pull request, it took 6 min 48 s. During the run, a person paused all the agents and caused a failure. `platform-agent versions` shows what happened:

| Attempt | Agents | End |
|---|---|---|
| 1 | `coder`, 9 calls, for US$ 0.1455 | Stopped by the pause |
| 2, about 2 minutes after the first one started | `reviewer`, 9 calls, for US$ 0.0912, and `coder`, 6 calls, for US$ 0.0930 | Finished |

The cases to test were:

| Case | Result |
|---|---|
| Pause all the agents | Done. The second attempt used the change that `coder` had already written, and did not pay for it again |
| Run a failed task again from the pages | Not reached. The run recovered from the failure that the person caused, so it never became a failed task |
| Kill a worker, and see another one continue | Not tested with a real run. The run ended first |
| Compare two versions of an agent | Partly. The page shows the current version of `coder`, with 5 runs, beside 4 runs from before the versions were recorded. `coder` has only one recorded version so far |

## What the agent still needs from a person

- Run the tests. No agent can do it, so a wrong test is only found by the CI.
- Approve the plan of a larger change, and review and merge every pull request.
- Ask for corrections that neither agent noticed.
