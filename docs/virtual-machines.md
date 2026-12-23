# Virtual machines

A project can work in one of the virtual machines on the homeserver, the same ones Cockpit shows. That gives the model
a complete computer: for installers, services and programs with windows, for trying an app it built, or to see what an
unknown program does to a real system. When a task is about the machine itself, all of it happens in there. Everything
else stays in the sandbox, which is faster and always offline.

It may do anything in there that you could. Its state is saved first, nothing is undone by itself, and you decide
afterwards whether to keep it or put it back.

## Turning it on

1. On the server, choose which machines RE Bench may use. Machines you don't choose stay out of its reach.

   ```bash
   cd ~/rebench
   vm/setup.sh            # lists them and asks; or: vm/setup.sh name [name…]
   ```

2. In each of those machines, once, in its own terminal (Cockpit shows its screen), then restart it:

   ```bash
   sudo apt install -y qemu-guest-agent
   ```

   That small program runs the commands and moves the files, so RE Bench needs no password and no network to it. To
   let the model open programs with windows, also turn on automatic login there (Settings, System, Users). If you don't,
   it can do that itself.

3. In RE Bench, **Hardware** now shows the machine. Press **Use in a new project**, pick it under **Options** when you
   start something, or switch it on later in a project's Hardware tab.

`vm/setup.sh --off` ends it: the helper is removed and the machines stay as they are.

## What happens in a run

1. The first time the model wants the machine, the run waits for your OK. The card shows what it would do first. If it has
   to download something, you can allow that right there.
2. The machine's state is saved: its disk and, if it is on, its memory too. That is the point you can go back to.
3. Its network is set the way the project says and it is turned on.
4. The model works in it: it runs commands, installs things, opens programs, clicks, drags, types and restarts it. Every
   command, copied file and picture of the screen is a step you can open.
5. When it's done, it says so. Nothing is undone, and nothing waits for you.

## Afterwards you decide

Under the answer, and on the Hardware page:

- **Go in and look** opens the machine in Cockpit. It is turned on if it's off, and stays on until you turn it off.
- **Ask for the next thing** as usual. The model goes on in the same machine, with everything still in it.
- **Put it back as it was** undoes what the run did, and everything done in the machine since, what you did yourself too.
  It asks you once more before it does.
- **Keep it like this** when you're happy with it. The state from before stays for now, in case you change your mind.

You don't have to answer. The machine stays on for 2 hours so you can look, then it is turned off, and the choice is still
there. **Leave it on** keeps it on until you turn it off, for example with a program the model left running for you. When several runs worked in it, the Hardware page lists them, and you can go back to before any of them.

If the machine was on already, it always asks first. It is saved with everything that is open in it, and stays on for you
afterwards, with the programs the model left running. One project can use a machine at a time. If a model needs the memory, a machine you haven't gone into is turned
off early.

## Choices per project (Hardware tab)

| Choice | Normally | Also possible |
|---|---|---|
| Its network | None. For apps: internet only | **Internet only**: no other device at home, nothing on this server. **Its normal network**: whatever it can always reach |
| After a run | Leave it, you decide | **Put it back by itself**: 10 minutes after the run everything it did is undone, unless you went in |
| Ask me first | On, once per run | Off. When the machine is already on it asks anyway |

A clean-room rebuild puts the machine back between studying the original and writing the new app. It asks before it does.

## What the model can do in it

| Tool | What it does |
|---|---|
| `vm_run` | Runs a command as root, or as the user who is logged in on its screen. Up to an hour. A test the model wrote itself gets a minute: one that isn't done by then usually hangs |
| `vm_copy` | Copies project files to `/srv/rebench` in the machine, or files from it into the project's `vm` folder. Up to 1 GB at a time |
| `vm_screen` | Takes a picture of the screen. Clicks with every button, drags, scrolls, types, and presses or holds keys. The model is told when a click changed nothing, and gets a larger picture of that place. Every picture is also a file in the project's `screens` folder, which the model can open in the sandbox to read or measure something exactly |
| `vm_reset` | Puts the machine back to how it was at the start. Only where you chose **Put it back by itself** |

## How it stays safe

- **RE Bench can't reach libvirt.** Whoever controls libvirt controls the server. Only the helper (`vm/rebench_vm.py`)
  can, in a container of its own without a network. RE Bench asks it for one of a few fixed operations through a socket
  that only the two of them share, and only for the machines you chose.
- **Off until you switch it on**, per project.
- **"Internet only" is a rule in the server's own firewall**, outside the machine, so nothing inside can lift it.
- **What comes out of a machine is untrusted**, like an uploaded file: links and odd paths are refused, sizes are limited.
- **Only you put it back.** The model has no tool for that, unless you chose **Put it back by itself**.
- **Nothing gets lost in between.** If RE Bench or the server restarts in the middle, what was done in the machine and your
  choice are still there. If something fails at the end, the Hardware page says so and offers to try again.

## Good to know

- Saving a state needs a disk in qcow2 format, which is what Cockpit makes. A machine with UEFI has not been tried.
- Saved states take disk space on the server. The newest 3 from before runs are kept, and the oldest one you haven't decided
  about. The Hardware page lists them; you can go back to one or delete it.
- Turning a machine on needs its memory plus 1.5 GB free. If there is less, the run says so and carries on without it.
- The live picture on the Hardware page is only a look. To use the machine yourself, press **Go in and look**. That opens
  Cockpit on port 9090 of the server. If yours is on another port, set `COCKPIT_PORT` in `.env`; empty hides the link.
- After a run the machine keeps the network that run had, until it is turned off or you press **Give it its normal
  network**. Turned on in Cockpit, it has its normal network.
- When the model restarts the machine or turns it off, RE Bench waits until it is up again, or turns it on when it's needed.
- A desktop that has gone dark and locked itself is woken up and unlocked when the model wants to look at it or click in it.

## Checks

- `bench/test_vm.py`: RE Bench's side with a pretend machine, including everything that can go wrong. No VM needed.
- `vm/test/make_guest.sh` makes a throwaway Ubuntu machine called `rebench-selftest`, `vm/test/check_vm.py` checks the
  helper against it, and `make_guest.sh remove` takes it away again. Never point the check at a machine you care about.
