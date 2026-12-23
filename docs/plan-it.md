# Plan it

A job is only as good as its prompt. **Plan it**, the tab beside *Take apart* and *Build an app* on Home, lets you work the prompt
out with the model. You don't have to: the other two tabs start right away, as always. In a project you already have, **Plan it**
above the box does the same.

## How it goes

1. Write a few words about what you have in mind and press **Plan it**. You don't have to say whether it is something to build or
   something to take apart; that comes out of the plan.
2. It says what is hard or risky, and asks up to three short questions at a time. Tap an answer or write your own.
3. When it knows enough, it writes **the prompt**: what you get, what you agreed, and when it is done. It is in the panel beside
   the talk (on a phone: the tab *Prompt*). *Word for word* shows exactly what the job will be told.
4. **Change it** yourself, or say what should be different.
5. **Build it** or **Start** begins the job with that prompt.

Nothing is built, run or changed while you plan. The model can look into the project's files and, if the web is on, look things
up. It can't write files, run programs or use a virtual machine.

## Steps

Most jobs are one step. A big one can have up to five, each a job of its own with all its rounds. After each step it stops, so
you can look and change the prompt; **Stop after each step** turns that off. If a job says that its step isn't finished, you can
go on with it, go on to the next one, or keep planning.

## Good to know

- An answer takes about 10 to 45 seconds. The server has one model for one thing at a time, so while a job runs the answer comes
  after it.
- What you said stays with the project. The model hears what changed since: new files, a finished step, your own changes to the
  prompt.
- A virtual machine picked while planning gets internet if something is built, and no network if something is taken apart, unless
  you choose differently in the project.
- A clean-room rebuild can't be planned this way, because whoever plans it would have seen the original.

## For whoever works on the code

`app/talk.py` has all of it. An answer is a run like a job, in the same queue (`runs.talk` points to its row in the table
`talk`), and is deleted when it is given. Every message is stored word for word as the model saw it, so the model server only has
to read what is new. The plan is in the table `plans`; a job that does one of its steps has `runs.step` and `runs.title`. A
project that was planned before its kind was known has `projects.undecided`. The pages: `app/static/talk.js`. Checks:
`bench/test_talk.py`.
