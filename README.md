# Decision Chronicle

Chronicle keeps a record of every [Claude Code](https://code.claude.com) session on your computer. Each session gets two files: one with everything that was said and done, and one with the big picture.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/how-dark.svg">
  <img src="images/how-light.svg" alt="Chronicle reads the session files of Claude Code and writes two files for each session: detail.html with everything, and summary.md with the big picture.">
</picture>

Claude Code deletes its own session files, after 30 days unless you change that. Chronicle's stay until you delete them.

## Install

For macOS on Apple silicon and Linux on x86_64.

```bash
curl -fsSLO https://github.com/ehzawad/claude-prompt-history/releases/latest/download/install.sh
bash install.sh
```

From then on Chronicle records in the background, starting with the sessions that are already there. To record only when you run `chronicle process`, install with `bash install.sh --no-service`.

## Use

| Command | What it does |
|---|---|
| `chronicle list` | list the sessions and number them |
| `chronicle open 3` | open the page with everything in session 3 |
| `chronicle show 3` | print its summary and facts |
| `chronicle search TEXT` | find sessions by what was said or done |
| `chronicle prompts` | print every prompt of the project in this folder |
| `chronicle process` | record now, then summarize the 10 newest sessions |
| `chronicle story` | tell how the project in this folder went |
| `chronicle insight` | make a page of charts about how you use Claude Code |
| `chronicle delete 3` | delete the record of session 3 |
| `chronicle doctor` | check that everything works |

`chronicle -h` lists the rest.

## Everything: `detail.html`

Every prompt, reply, tool call and result in order, with the work of agents inside the step that started them. It is one page that opens offline, with search and links to every step.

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

## What leaves your computer

Recording sends nothing anywhere. A summary, a story and the observations on the charts are calls to Claude through your own `claude` login, and they use your plan. They happen only when you run the command. `chronicle config summaries on` writes summaries automatically, with at most 40 calls a day. Claude through Bedrock, Vertex or Foundry is not supported.

Chronicle hides the passwords and keys it recognizes before it writes or sends anything. **No program recognizes all of them, so treat the records as you treat the sessions themselves.** Only your user account can read the files.

## Files

```
~/.chronicle/sessions/PROJECT/SESSION/
    detail.html       everything
    summary.md        the big picture
    summary.json      the same for programs
    record.jsonl.gz   what the others are made from
    files/            images and documents of the session
```

## Update and remove

`chronicle update` installs the latest version, also over 0.12, whose records stay as they are and can still be searched. If it fails with 0.12 on a new Linux system, run the two install lines instead.

`chronicle uninstall` removes the program and keeps the records. `chronicle uninstall --purge` deletes them too, after asking.
