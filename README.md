# Decision Chronicle

Chronicle keeps a record of every [Claude Code](https://code.claude.com) session on your computer. Each session gets two files: one with everything that was said and done, and one with the big picture.

**The problem.** When you build something with Claude Code, the reasons behind it are in the conversation: what you asked for, what was tried and given up, what was decided and why. Your code only keeps the result. And Claude Code deletes its own session files, after 30 days unless you change that. A few weeks later you can still see what was built, but nobody can tell you why.

**The idea.** The conversation is the best documentation of your project, and it has already been written. So Chronicle keeps it: by itself, in plain files on your own computer, until you delete them. You can open every session as a page, search all of them, and copy one to share it. Recording never uses Claude. Only when you ask for it, Claude reads a session and writes down in short what came of it, what was decided and why, and what is still open.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/how-dark.svg">
  <img src="images/how-light.svg" alt="Chronicle reads the session files of Claude Code and writes two files for each session: detail.html with everything, and summary.md with the big picture.">
</picture>

## Install

For macOS on Apple silicon and Linux on x86_64.

```bash
curl -fsSLO https://github.com/ehzawad/claude-prompt-history/releases/latest/download/install.sh
bash install.sh
```

From then on Chronicle records every session in the background. This happens on your computer and does not use Claude. `bash install.sh --no-service` installs it without that. At the end the installer says what runs and how to turn it off.

## You decide what runs

There are two switches. The background service records, without using your Claude plan, and is on after the first installation. Automatic summaries use your plan and are off. So everything is recorded, and you get a summary only when you ask for one.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/switches-dark.svg">
  <img src="images/switches-light.svg" alt="Two switches decide what runs by itself. After the first installation the service is on and records every session in the background, without Claude. Automatic summaries are off; they need the service and use your Claude plan.">
</picture>

| To | Run |
|---|---|
| stop recording in the background; what is recorded stays | `chronicle service off` |
| start it again | `chronicle service on` |
| see whether it is running | `chronicle service` |
| record everything new once, now | `chronicle record` |
| have summaries written automatically | `chronicle config summaries on` |

- **The service makes way for other programs:** it runs at low priority.
- **At the start, and after a break,** it catches up: it records every session that is new or has changed, as long as Claude Code still has it.
- **An update** leaves both switches as you set them, and the service goes on recording the same Claude Code folder.
- **While the service is off,** record at least every few weeks. What Claude Code deletes before Chronicle has recorded it is lost.
- **To leave out a project,** use `chronicle config skip_projects NAME`, or several names with commas between them. Nothing new of it is recorded or sent to Claude.
- **Where the service cannot run,** as in most containers, a first installation goes without it and says so.
- **To choose while installing or updating,** use `bash install.sh --service` or `bash install.sh --no-service`.

## Commands

| Record | |
|---|---|
| `chronicle record` | record what is new; Claude is not used |
| `chronicle process` | record what is new, then summarize up to 10 of the newest sessions |

| Both take | |
|---|---|
| `--project NAME` | only the sessions of this project, such as `deepseek-harness`; without a name, of the one in this folder |
| `--session ID` | only this session |
| `--dry-run` | only say what would be done, with the ids of the sessions that would be recorded |

| Look | |
|---|---|
| `chronicle list` | list the newest 25 sessions and number them; `--all` lists every one |
| `chronicle open 3` | open the page with everything in session 3 |
| `chronicle show 3` | print its summary and facts |
| `chronicle copy deepseek-harness ~/Desktop` | copy the sessions of a project into a new folder there; with a number instead of the name, only that session |
| `chronicle search TEXT` | find sessions by what was said or done; `--full` also searches what tools printed |
| `chronicle prompts` | print every prompt of the project in this folder |
| `chronicle story` | tell how the project in this folder went, from its summaries; uses Claude |
| `chronicle insight` | make a page of charts about how you use Claude Code; uses Claude for the observations |

| Tidy up and set up | |
|---|---|
| `chronicle delete 3` | delete what is recorded of session 3 and stop recording it |
| `chronicle restore` | list the deleted sessions; with an ID, record again what Claude Code still has of it |
| `chronicle service` | say whether the background service is running; `on` and `off` switch it |
| `chronicle config` | show the settings and what they do |
| `chronicle doctor` | check that everything works, and say what to do if not; `--verify` also reads every record |
| `chronicle update` | install the latest version |
| `chronicle uninstall` | remove Chronicle; what it recorded stays |

A session is named by its number in the last list, the first 4 or more characters of its id, or words of its title in quotes. One that is not recorded yet has only its id, which `chronicle process --dry-run` shows. A project is named by its folder or the last part of that. Add `-h` to any command to see all its options.

The background service records all projects. To choose yourself what is recorded, turn it off with `chronicle service off`. For example, this records one project and nothing else, lists and numbers its sessions, and opens the page of the newest one:

```bash
cd ~/deepseek-harness
chronicle record --project
chronicle list --project
chronicle open 1
```

`chronicle record` ends with the full path of the folder in which the sessions are:

```
Recorded 3 sessions: 3 new.
Saved in:
  /home/sam/.chronicle/sessions/deepseek-harness
```

None of this uses Claude. `chronicle process --session 1` then writes the summary of that session: one call to Claude, more if it is long.

Or to record one session and nothing else, also without Claude. The first command shows what is new, with the id of each session:

```bash
chronicle record --dry-run
chronicle record --session 5e81c0d4
chronicle open 5e81c0d4
```

## Everything: `detail.html`

Every prompt, reply, tool call and result in order, with the work of agents inside the step that started them. It is one page that opens offline, with search and links to every step. Recording makes it, without Claude. `chronicle open 3` opens it, `chronicle show 3` prints where it is, and [Files](#files) tells the folder.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/page-dark.svg">
  <img src="images/page-light.svg" alt="The page of an invented session: its facts, the user's prompts, and Claude's steps with their tool calls.">
</picture>

## The big picture: `summary.md`

What came of the session, what was decided and why, and what is still open. Decisions link to the place in the page where they were made. Claude writes the text; Chronicle counts the numbers in the table. Until a summary is written, the file holds only the facts.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/summary-dark.svg">
  <img src="images/summary-light.svg" alt="The summary of the same session: outcome, facts, what happened, decisions and what is still open.">
</picture>

## Your prompts: `chronicle prompts`

Everything you typed, the oldest session first. Without a name it takes the project in this folder; `--session ID` takes one session and `--all` every project.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/prompts-dark.svg">
  <img src="images/prompts-light.svg" alt="What chronicle prompts prints for an invented project: three sessions, the oldest first, and every prompt with its time.">
</picture>

## System design

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/design-dark.svg">
  <img src="images/design-light.svg" alt="The system design: your commands or the background service start the recorder, which reads the session files of Claude Code and writes the records and the index in the folder .chronicle; summaries, stories and charts call Claude, through your own claude command.">
</picture>

- **There is no server.** Chronicle is one program for your user account. The background service is the same program, started by launchd on macOS and by systemd on Linux.
- **The record is the source.** `detail.html`, the facts and the index are made from `record.jsonl.gz` and `files/`, and can be made again. What Claude wrote and the log of Claude calls cannot. For a backup, copy the whole folder.
- **Claude is reached in one place,** for summaries, stories and the observations on the charts. Each call is noted before it starts, so a crash cannot hide one, and a stored answer to the same question is used again.

## The way of one session

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/flow-dark.svg">
  <img src="images/flow-light.svg" alt="The way of one session: Chronicle notices it, reads it, hides secrets, stores the record, makes the page and the index, all without Claude. Only when you ask, it shortens the session, asks Claude, checks the answer and writes the summary.">
</picture>

**When it records.** `chronicle record` and `chronicle process` record at once, with `--session` or `--project` only what you name. The background service normally looks for changes every 20 seconds. It records a new session right away, and then again when nothing was written to it for 5 minutes, or at the latest 30 minutes after it was last recorded. So the newest prompts of a running session can be missing for a while.

**When it summarizes.** `chronicle process` summarizes the newest sessions that need it, except those written to in the last 5 minutes. `--session ID` does so anyway. If a call fails, the last good summary stays.

## What leaves your computer

Recording sends nothing anywhere. A summary, a story and the observations on the charts are calls to Claude through your own `claude` login, and they use your plan. They happen only when you run the command, or, for summaries, when you turned them on; then at most 40 calls a day are made automatically. `chronicle config daily_cap N` changes that. The setting `session_titles`, which is off at first, shows Claude the titles of recent sessions when a session starts. Claude through Bedrock, Vertex or Foundry is not supported.

Chronicle hides the passwords and keys it recognizes in the text that it records or sends. It cannot see them inside images and documents, and it keeps the output of commands that still run as it is until it records them, in a folder `pending`. **No program recognizes every secret, so treat the records as you treat the sessions themselves.** Only your user account can read the files.

## Files

```
~/.chronicle/sessions/PROJECT/SESSION/
    detail.html       everything
    summary.md        the big picture
    summary.json      the last summary, for programs
    record.jsonl.gz   what the others are made from
    files/            images and documents of the session
~/.chronicle/stories/      what `story` and `insight` wrote
~/.chronicle/chronicle.db  the index and the log of Claude calls
~/.chronicle/config.json   your settings
```

`PROJECT` is the last part of the folder you worked in: `/home/sam/deepseek-harness` becomes `deepseek-harness`. A second project with the same name gets the folder above in front, such as `old-deepseek-harness`. You can rename these folders; Chronicle goes on in them. `SESSION` is the id of the session.

To read or share what is recorded somewhere else, copy it. `chronicle copy deepseek-harness ~/Desktop` makes the folder `deepseek-harness-sessions` there, and in it one folder for each session, such as `2026-05-04-fix-the-retry-loop-5e81c0d4`. Nothing is overwritten. Look through a copy before you give it to somebody: it holds everything that was said and done.

## Update and remove

`chronicle update` installs the latest version. If a new version does not start, the one before is put back.

`chronicle uninstall` removes the program and keeps the records. `chronicle uninstall --purge` deletes them too, after asking.
