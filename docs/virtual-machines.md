# Virtual machines

A project can work in one of the virtual machines on the homeserver, the same ones Cockpit shows. That gives the model
a complete computer: for installers, services and programs with windows, for trying an app it built, or to see what an
unknown program does to a real system. Everything else stays in the sandbox, which is faster and always offline.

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
   let the model open programs with windows, also turn on automatic login there (Settings, System, Users).

3. In RE Bench, **Hardware** now shows the machine. Press **Use in a new project**, pick it under **Options** when you
   start something, or switch it on later in a project's Hardware tab.

`vm/setup.sh --off` ends it: the helper is removed and the machines stay as they are.

## What happens in a run

1. The first time the model wants the machine, the run waits for your OK. The card shows what it would do first.
2. The machine's state is saved: its disk and, if it is on, its memory too.
3. Its network is set the way the project says and it is turned on.
4. The model works in it. Every command, copied file and picture of the screen is a step you can open.
5. After the run it stays on for 10 minutes, in case you ask something more. Then it is put back exactly as it was.

If the machine was on already, it always asks first, because what you do in it meanwhile is lost when it is put back.
One project can use a machine at a time. If a model needs the memory, a machine that is only waiting is put back early.

## Choices per project (Hardware tab)

| Choice | Normally | Also possible |
|---|---|---|
| Its network | None. For apps: internet only | **Internet only**: no other device at home, nothing on this server. **Its normal network**: whatever it can always reach |
| After a run | Put it back as it was | Keep what changed. It is turned off, and the states from before the last 3 runs are kept to go back to |
| Ask me first | On, once per run | Off. When the machine is already on it asks anyway |

A clean-room rebuild always puts the machine back between studying the original and writing the new app.

## What the model can do in it

| Tool | What it does |
|---|---|
| `vm_run` | Runs a command as root, or as the user who is logged in on its screen. Up to an hour |
| `vm_copy` | Copies project files to `/srv/rebench` in the machine, or files from it into the project's `vm` folder. Up to 1 GB at a time |
| `vm_screen` | Takes a picture of the screen. Clicks, scrolls, types and presses keys |
| `vm_reset` | Puts the machine back to how it was at the start of the run |

## How it stays safe

- **RE Bench can't reach libvirt.** Whoever controls libvirt controls the server. Only the helper (`vm/rebench_vm.py`)
  can, in a container of its own without a network. RE Bench asks it for one of a few fixed operations through a socket
  that only the two of them share, and only for the machines you chose.
- **Off until you switch it on**, per project.
- **"Internet only" is a rule in the server's own firewall**, outside the machine, so nothing inside can lift it.
- **What comes out of a machine is untrusted**, like an uploaded file: links and odd paths are refused, sizes are limited.
- **Nothing is left behind.** If RE Bench or the server restarts in the middle, the machine is put back afterwards.
  If that ever fails, the Hardware page says so and offers to try again.

## Good to know

- Saving a state needs a disk in qcow2 format, which is what Cockpit makes. A machine with UEFI has not been tried.
- Saved states take disk space on the server. The Hardware page lists them; you can go back to one or delete it.
- Turning a machine on needs its memory plus 1.5 GB free. If there is less, the run says so and carries on without it.
- The live picture on the Hardware page is only a look. To use the machine yourself, open it in Cockpit.

## Checks

- `bench/test_vm.py`: RE Bench's side with a pretend machine, including everything that can go wrong. No VM needed.
- `vm/test/make_guest.sh` makes a throwaway Ubuntu machine called `rebench-selftest`, `vm/test/check_vm.py` checks the
  helper against it, and `make_guest.sh remove` takes it away again. Never point the check at a machine you care about.
