# Contest Ansible playbooks

Run the commands from this directory so Ansible loads `ansible.cfg`. The
playbooks assume Ubuntu contestant machines and judgehosts installed from
source under `/opt/domjudge`. If any machine runs Ubuntu 20.04, read
[Controller version](#controller-version) first.

```sh
ansible-galaxy collection install -r requirements.yml
cp -R inventories/example inventories/site   # ignored by Git
# Edit inventories/site/hosts.yml and the files in inventories/site/group_vars/.
ansible-playbook -i inventories/site/hosts.yml playbooks/discover.yml
```

Keep contestant machines in `contestants`, judge servers in `judgehosts`, the
contest DNS server in `dns_servers`, the contest time server in `ntp_servers`
and web servers that need a certificate in `https_servers`. Use `--limit seat-01` to try a playbook on one machine first.

| Playbook | Use |
| --- | --- |
| `discover.yml` | Write `discovered.ini` with a `reachable` group and `unreachable_hosts.log`. |
| `create-accounts.yml` | Create the `contest_accounts` with fixed UIDs, locked. Existing accounts are left alone. See [Contest accounts](#contest-accounts). |
| `account-control.yml` | Show, unlock, lock, log out or set the password of a contest account. See [Contest accounts](#contest-accounts). |
| `remove-user.yml` | Remove a contest account, its home directory and every other file its UID owns, then check that nothing is left. See [Removing an account](#removing-an-account). |
| `install-vscode-extensions.yml` | Install missing extensions for a user. Run before `enable-ufw.yml` blocks the Marketplace. |
| `setup-netrc.yml` | Write per-host DOMjudge credentials to a user's `~/.netrc`. |
| `setup-local-dns.yml` | Serve `contest_dns_records` from dnsmasq on `dns_servers` and resolve them on contestants and judgehosts. See [Contest DNS and HTTPS](#contest-dns-and-https). |
| `setup-hosts-file.yml` | Write `contest_dns_records` into `/etc/hosts` on contestants and judgehosts instead of running a DNS server. See [Contest DNS and HTTPS](#contest-dns-and-https). |
| `setup-ca.yml` | Create the contest CA, install certificates on `https_servers` and trust the CA on contestants and judgehosts. See [Contest DNS and HTTPS](#contest-dns-and-https). |
| `trust-ca.yml` | Trust a CA certificate made elsewhere, in the system trust store and in Firefox. See [Trusting a CA made elsewhere](#trusting-a-ca-made-elsewhere). |
| `sync-time.yml` | Serve time from `ntp_servers` and keep the contestant machines' clocks in step with it. See [Time](#time). |
| `disable-bluetooth.yml` | Stop and mask Bluetooth. |
| `screen-on.yml` | Keep the contestant screens on, lock and login screens included, with a virtual mouse; changes no setting. `-e state=off` undoes it. Written by Claude and not verified; use with care. See [Keeping screens on](#keeping-screens-on). |
| `disable-usb-storage.yml` | Stop USB drives, card readers and external disks from working; keyboards and mice are unaffected. See [USB storage](#usb-storage). |
| `enable-usb-storage.yml` | Undo `disable-usb-storage.yml`, drives left plugged in included. See [USB storage](#usb-storage). |
| `enable-ufw.yml` | Replace all UFW rules with the contest policy, on one machine first and then on the rest in parallel. Pings cannot go out, over IPv4 or IPv6. |
| `disable-ufw.yml` | Disable UFW. |
| `check.yml` | Check, without changing anything, that every machine is as the contest needs it at a point of the day. See [Checks](#checks). |
| `collect-files.yml` | Copy a path from every contestant machine to the controller, one archive per machine. See [Collecting files](#collecting-files). |
| `restore-files.yml` | Unpack one machine's archive on another, for a contestant who moves. See [Moving a contestant](#moving-a-contestant). |
| `send-file.yml` | Copy a file. Pass `-e dest_owner=...` or `-e dest_mode=...` when needed. |
| `run-command.yml` | Run a shell command as root and show its output. |
| `shutdown.yml` | Power the contestant machines off, or another group with `-e target=room334`; needs `-e confirm=yes`. Leaves the controller on. Only each contestant machine's power button starts it again, since their network cards cannot wake them. |
| `configure-judgehost.yml` | Write the API credentials, drop the SUID bit from `runguard` and create the run accounts. |

## Controller version

Ubuntu 20.04 ships Python 3.8, and ansible-core 2.20 and later refuse it with
`Ansible requires Python 3.9 or newer on the target`. If any managed machine
runs 20.04, run the playbooks with ansible-core 2.19, the last release that
supports Python 3.8; it manages newer Ubuntu releases as well. Installing a
newer Python on the 20.04 machines does not help: the `apt` module falls back
to the system Python 3.8, the only one python3-apt is built for.

ansible-core 2.19 needs Python 3.11 to 3.13 on the controller, so install it in
a virtual environment rather than with Homebrew:

```sh
python3 -m venv ~/ansible-2.19
~/ansible-2.19/bin/pip install 'ansible-core>=2.19,<2.20' passlib
~/ansible-2.19/bin/ansible-galaxy collection install -r requirements.yml
```

Then use `~/ansible-2.19/bin/ansible-playbook`. `passlib` is needed to hash
passwords with Python 3.13 or on macOS.

## Running on reachable machines only

Playbooks continue past offline machines. `enable-ufw.yml` stops the whole run
if its first machine fails, since that may mean the policy locks out SSH, so
limit it to the machines found by `discover.yml`:

```sh
ansible-playbook -i inventories/site/hosts.yml -i discovered.ini playbooks/enable-ufw.yml --limit 'contestants:&reachable' -f 50
```

## Variables

- `contest_accounts`: `{name, uid}` of each contest account, one per day. Each
  gets a group of the same name with GID equal to the UID. These are also the
  only accounts `remove-user.yml` may remove; it refuses system accounts and
  the SSH login Ansible uses as well.
- `ufw_management_network`: CIDR allowed to SSH in. It must contain the address
  Ansible connects from, or the playbook stops before touching the firewall.
- `ufw_outbound_rules`: `{ip, port, proto}` destinations contestants may reach.
  `proto` defaults to `tcp`.
- `domjudge_run_ids`: judge daemon numbers per judgehost, e.g. `[2, 3]` for
  `domjudge-run-2` and `domjudge-run-3`.
- `contest_domain`: the domain every contest name sits under. Avoid `.local`,
  which Ubuntu resolves over mDNS without asking DNS; `.internal` is reserved
  for private networks.
- `contest_dns_server`: the address dnsmasq listens on and clients query. It
  must belong to the `dns_servers` host, and contestants need a UDP port 53
  entry for it in `ufw_outbound_rules`. Not needed with `setup-hosts-file.yml`.
- `contest_dns_records`: `{name, ip}` records with IPv4 addresses, for
  `setup-local-dns.yml` or `setup-hosts-file.yml`. A name may appear more
  than once. `setup-local-dns.yml` needs every name under `contest_domain`;
  names on a certificate must be under it either way.
- `tls_server_names`: names on an `https_servers` host's certificate, all under
  `contest_domain`.
- `tls_reload_service`: optional service on an `https_servers` host to reload
  when its certificate changes, e.g. `nginx`.
- `contest_ntp_server`: the IPv4 address of the `ntp_servers` host. Contestants
  need a UDP port 123 entry for it in `ufw_outbound_rules`.
- `contest_timezone`: optional time zone that `sync-time.yml` sets on every
  machine it touches, e.g. `Asia/Shanghai`.
- `check_blocked_targets`, `check_free_space_paths`, `check_min_free_mb`,
  `check_max_time_offset`, `check_firefox_url`: optional settings of
  `check.yml`; see [Checks](#checks).

The contest variables live in `group_vars/all.yml`. Copy that file from
`inventories/example` into a site inventory created before it existed.

`setup-netrc.yml` reads a controller-side CSV with the columns
`ip,oj_username,oj_password`. Rows are matched against each host's
`ansible_host`, or its inventory name when `ansible_host` is unset. A host
without a row fails. Keep the CSV out of the repository.

## Contest accounts

Create all the accounts before the practice day. `create-accounts.yml` asks
for one initial password and creates every account in `contest_accounts`
locked, with its fixed UID and GID, so a deleted account's UID never passes to
the next day's account. It stops on a machine where an account exists with
other numbers, or where another user or group holds one of the numbers;
renumbering would leave the account's files outside its home directory under
the old UID. Rerunning it only creates missing accounts and never locks or
changes the password of an existing one, so it is safe on a replaced machine
during the contest.

It also removes the accounts' entries from `/etc/subuid` and `/etc/subgid`,
which `useradd` fills in. Where `uidmap` is installed, those subordinate IDs
would let a contestant run processes and write files under other UIDs
(rootless containers, `unshare`), out of reach of the logout and removal
below.

`account-control.yml` takes `-e op=...` and, except for `status`,
`-e account=...`:

| `op` | Effect |
| --- | --- |
| `status` | Show whether each account exists, is locked and has people logged in. |
| `unlock` | Lock every other contest account, then unlock this one, so only one day's account accepts logins. |
| `lock` | Refuse new logins. People already logged in stay, but cannot unlock a locked screen. |
| `logout` | Lock the account, end its sessions and kill its processes, fork bombs included. Use this when the contest ends. |
| `password` | Prompt for a new password and set it, keeping the account locked or unlocked as it was. |

Every run checks the result on each machine, fails the machines that did not
reach it and ends with one line per account across all machines, e.g.
`day1: unlocked 297 | locked 3: seat-017, seat-042, seat-101`. Rerun with
`--limit` for the machines it names.

Each contest day:

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/discover.yml
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=before -e account=day1
# A few minutes before the start:
ansible-playbook -i inventories/site/hosts.yml -i discovered.ini playbooks/account-control.yml --limit 'contestants:&reachable' -f 100 -e op=unlock -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=during -e account=day1
# When the contest ends:
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml -e op=logout -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/collect-files.yml -f 50 -e account=day1 -e src_path=/home/day1/contest -e dest_dir=collected/day1
# Afterwards, before the next day:
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml -e user_to_remove=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=after -e account=day1
```

Time an unlock of every machine on the practice day and raise `-f` if it is
too slow; a macOS controller may need a higher `ulimit -n` for many forks.
`-e new_password=...` skips the password prompt but leaves the password in the
shell history.

### Removing an account

End the contest for the account with `account-control.yml -e op=logout` first.
`remove-user.yml` stops on every machine at once, removing nothing, if the
account is still unlocked or someone is logged in to it anywhere, so a
mistyped name during a contest cannot wipe the contestants' work.

Otherwise it deletes the account's crontab, stops its lingering user
services, ends its sessions, kills its processes and removes the account with
its home directory. Next it searches every local writable filesystem (ext4, xfs,
btrfs, tmpfs and the like, including `/tmp`, `/var/tmp`, `/dev/shm`,
`/dev/mqueue`, `/var/crash` and `/run/lock`) for files the account's UID still
owns, deletes them, searches again and fails the machine if anything is left.
Paths it removed outside the home directory are shown per machine, and a last
line sums up all machines.

The search never crosses into another filesystem and never removes a mount
point, so network shares, removable media under `/media`, read-only
filesystems and other users' `/run/user` directories are left alone. It reads
the whole disk twice, which can take a minute on each machine.

A directory the account created stays if it holds files of another user; the
run fails and names it so that you can look before deleting it by hand.
Rerunning is safe: once the account is gone, the playbook still kills the
processes of its configured UID and clears its files, unless another account
holds that UID. `create-accounts.yml`
would recreate the account empty and locked.

### Passwordless sudo

`contest-sudo.yml -e account=day1` gives the account `sudo` without a
password, through a file of its own, `/etc/sudoers.d/contest-day1`, which
`visudo` checks before it is put in place. `-e sudo=false` removes that file
again; root shells opened before then go on. Each run then tries `sudo -n`
as the account and fails the machines where the result is not the one
asked for. `remove-user.yml` removes the file with the account.

With it the contestant is root, so the firewall, the USB block and the
removal of the other days' files no longer hold against them, and nothing in
`check.yml` notices. Give it only outside a contest, or when everyone
agrees the contestants may have it.

## Collecting files

`collect-files.yml` packs `src_path`, a directory or a file, on every
contestant machine and copies it to `dest_dir` on the controller as
`<machine>.tar.gz`, where `<machine>` is the name in the inventory, not the
machine's own hostname. Beside each archive, `<machine>.manifest.json` lists
every member with its type, size, modification time and, for files, its
SHA-256. A relative `dest_dir` is taken from the directory you run
`ansible-playbook` in; `collected/` there is ignored by Git.

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/collect-files.yml -f 50 -e account=day1 -e src_path=/home/day1/contest -e dest_dir=collected/day1
```

It refuses to start on a machine where `account` is unlocked or still has
processes, so that nothing changes while it packs: end the contest with
`account-control.yml -e op=logout` first. `-e live=true` skips that check.

The run ends with a summary such as `collected 118 of 120 machines into
...: 3456 files, 12.3 MiB`, followed by the machines where the path was
missing or empty, where tar warned, where an archive was kept from an earlier
run and the machines that failed. An archive from an earlier run is kept, so a
rerun only fills the gaps; pass `-e overwrite=true` to replace it. An archive
gets its name only once the controller has read it to the end, so an
interrupted copy never passes for a complete one.

The collection runs as root, so it never follows a contestant's symbolic
links: it refuses a machine where `src_path`, or a directory above it, is a
link, and packs links inside `src_path` as links. It also stays on the
filesystem `src_path` is on. The archive goes to the controller through the
SSH login without `become`, which would read it whole into memory. There is
no size limit, so a contestant who fills the directory fills the controller's
disk as well.

### Moving a contestant

To move a contestant to a spare machine during the contest, collect the old
machine without waiting for a logout, then restore its archive on the new
one:

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/collect-files.yml --limit seat-017 -e live=true -e src_path=/home/day1/contest -e dest_dir=collected/day1-moves
ansible-playbook -i inventories/site/hosts.yml playbooks/restore-files.yml --limit seat-140 -e account=day1 -e src_path=/home/day1/contest -e archive=collected/day1-moves/seat-017.tar.gz
```

`restore-files.yml` runs on exactly one machine. It refuses an archive that
holds anything but `src_path`, and a machine where `src_path` already exists
and is not an empty directory, so it never overwrites. tar unpacks the archive
with nothing but the account's user and group IDs, so whatever the archive
holds can only land where the account could write anyway. The files belong to
the account afterwards and keep the modes they had. Keep a note of which
machine each contestant moved from: at the end of the day both machines are
collected under their own names.

Then clear the old machine with `account-control.yml` and `remove-user.yml`,
both limited to it; without the limit the logout would end the contest on
every machine:

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml --limit seat-017 -e op=logout -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml --limit seat-017 -e user_to_remove=day1
```

The account is then missing on the old machine for the rest of the day, so
`check.yml` reports it there and its end-of-day collection fails. The later
days' accounts are still there, so it needs nothing more from the next day on.

## Contest DNS and HTTPS

Set these up before `enable-ufw.yml` blocks the network:

1. `setup-local-dns.yml` runs dnsmasq on `dns_servers` with
   `contest_dns_records`, then makes contestants and judgehosts send lookups
   under `contest_domain` to it and checks that every name resolves to exactly
   its records. Other lookups still resolve through the network's DNS servers;
   systemd-resolved sends them to the contest DNS server as well, and dnsmasq
   refuses everything outside `contest_domain`, so contestants cannot tunnel
   traffic through it. A name may have several records, for example to spread
   contestants over web servers; clients get all of them. Records
   have a TTL of 0: change a record and rerun with `--limit dns_servers` to move
   every client at once, for example to a standby domserver. Clients must use
   systemd-resolved, the Ubuntu default. The playbook deletes `/etc/hosts` lines
   for names under `contest_domain`, which would otherwise override DNS.

   For a contest with only a name or two, `setup-hosts-file.yml` does without
   a DNS server: it writes `contest_dns_records` into a block at the end of
   `/etc/hosts` on contestants and judgehosts, which each run replaces, and
   checks that every name resolves to exactly its records. It takes the names
   off every other `/etc/hosts` line, keeping the other names on that line,
   so only the block maps them. No `dns_servers` host, `contest_dns_server`
   or UDP port 53 rule is needed then. Use one playbook or the other:
   `setup-local-dns.yml` deletes the block's lines. Moving a name to another
   machine means rerunning the playbook on every client.
2. `setup-ca.yml` creates the contest CA in `pki/` on the controller (ignored
   by Git). It installs a certificate for `tls_server_names` on each
   `https_servers` host as `/etc/ssl/contest/server.crt` and
   `/etc/ssl/contest/server.key`, renewing it when less than 30 days remain.
   Contestants and judgehosts trust the CA system-wide, which covers `curl`,
   the DOMjudge submit client and the judgedaemon. Contestants also trust it in
   Firefox and in Chrome 132 or later; Chromium is not configured. Restart open
   browsers to pick it up.
3. Point the web server at the certificate. For DOMjudge, enable the HTTPS
   server block in its nginx site configuration with:

   ```nginx
   ssl_certificate     /etc/ssl/contest/server.crt;
   ssl_certificate_key /etc/ssl/contest/server.key;
   ```

   Then give `configure-judgehost.yml` an `https://` API URL using the contest
   name, such as `https://domjudge.contest.internal/api`.
4. Check from the contestants:

   ```sh
   ansible contestants -i inventories/site/hosts.yml -a 'curl -sS -o /dev/null -w "%{http_code}\n" https://domjudge.contest.internal/'
   ```

The CA carries a name constraint that limits it to `contest_domain`, so even
its key cannot vouch for any other site. Keep `pki/` private all the same, and
back it up: without it, the next certificate needs a new CA on every machine.
Firefox keeps an installed CA in each profile even after the policy is removed.

### Trusting a CA made elsewhere

When the web server's certificate comes from a CA made by hand or by someone
else, as for `cms.ac` in the runbooks, `trust-ca.yml` makes the machines trust
that CA:

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/trust-ca.yml -f 50 -e ca_file=pki/cms.ac/ca.crt -e ca_name=cms-ac-ca
```

`ca_file` is the CA certificate on the controller, taken from the directory
you run `ansible-playbook` in when relative; the playbook refuses a file that
is not a single CA certificate or that holds a private key. `ca_name`, by
default `trusted-ca`, is the file name it gets on the machines: on contestants
and judgehosts `/usr/local/share/ca-certificates/<ca_name>.crt`, added to the
system trust store with `update-ca-certificates --fresh`, and on contestants
also `/etc/firefox/policies/<ca_name>.crt`, which it adds to the `Certificates`
policy in `/etc/firefox/policies/policies.json`, keeping the other policies
there; an empty file counts as none. Running it again with another
`ca_file` and the same `ca_name` replaces the CA, and a rerun repairs a machine
that an earlier run left half done. Each machine then checks that the system
trust store holds the CA, and, with `check_firefox_url` set, opens that page
in a headless Firefox, which must accept its certificate. Browsers that are
already open must be restarted to pick the CA up. Chrome is not configured.

## Time

`sync-time.yml` installs chrony on the `ntp_servers` host and lets it serve
time to every address. It keeps whatever upstream sources chrony has, and with
`local stratum 10` it serves its own clock when none is reachable, so the
machines agree with each other even offline. On contestants and judgehosts
it makes systemd-timesyncd follow `contest_ntp_server` and nothing else, the
built-in fallback servers included, and waits up to a minute until each clock
has synchronized with it; timesyncd steps a clock that is far off at once.
With `contest_timezone` set, it also sets that time zone on the time server
and on every client, so desktop clocks show local time and `check.yml` reads
`contest_start` in it. Run it before the practice day, after the time server
has the right time, so that no clock jumps during a contest.

It refuses contestants whose `ufw_outbound_rules` lack UDP port 123 to
`contest_ntp_server`, since `enable-ufw.yml` would otherwise cut them off.
Installing systemd-timesyncd removes chrony or ntp from a contestant machine.

## Checks

`check.yml` reads the state of every machine, compares it with what the
contest needs at the `phase` given and changes nothing. It prints one line per
check, with the machines that have each problem, for example
`accounts: ok 137 | day1 is locked, not unlocked: seat-017, seat-042, seat-101`,
then fails every machine with a problem, so the run exits non-zero.

| `phase` | Contest accounts |
| --- | --- |
| `setup` | All exist, locked, with no processes. |
| `before -e account=day1` | `day1` and the later days exist, locked, with no processes; the earlier days are removed. Also right after `op=logout`. |
| `during -e account=day1` | As `before`, but `day1` is unlocked and may have processes. |
| `after -e account=day1` | `day1` and the earlier days are removed; the later days are locked. No file on a local writable filesystem belongs to the UID of a removed account. |

| Check | Fails when |
| --- | --- |
| `accounts` | An account is not as the table above says, belongs to any group but its own, or has subordinate IDs, or a process still runs under the UID of a removed account. |
| `firewall` | UFW is inactive, does not deny by default in either direction, lacks a rule from `ufw_outbound_rules` or the SSH rule for `ufw_management_network`, has any other rule, or lets IPv6 pings out. |
| `dns` | A name in `contest_dns_records` does not resolve to exactly its addresses. |
| `network` | A TCP destination in `ufw_outbound_rules` cannot be reached, or a destination in `check_blocked_targets` (default `1.1.1.1:443` and `223.5.5.5:443`) or SSH on the next contestant machine in the inventory can. |
| `https` | A TLS connection to a `tls_server_names` name fails, e.g. because the contest CA is not trusted. |
| `firefox` | Only with `check_firefox_url` set, e.g. `https://cms.ac/`: a headless Firefox cannot open that page, or does not accept its certificate. The line gives Firefox's error code, such as `MOZILLA_PKIX_ERROR_CA_CERT_USED_AS_END_ENTITY` for a CA certificate that the server uses as its own. Firefox runs as `nobody` with a fresh profile, removed afterwards, under the system-wide Firefox policies, so it trusts what the contestants' Firefox trusts. It takes about 7 seconds and a few hundred MB per machine, so it is left out with `-e phase=during` unless `-e check_firefox_during=true` is passed. |
| `usb` | The block of `disable-usb-storage.yml` is missing, or `usb_storage` or `uas` is loaded. |
| `bluetooth` | `bluetooth.service` exists and is not masked. |
| `time` | The clock is not synchronized or follows another server than `contest_ntp_server`; or `contest_ntp_server`, asked for the time from the machine, does not answer within 3 seconds, answers that it is not synchronized itself, or gives a time more than `check_max_time_offset` seconds (default 1) away from the clock. The kernel goes on counting a clock as synchronized for hours after the last answer, so only the direct question shows a time server that has stopped answering. |
| `disk` | A path in `check_free_space_paths` (default `/home` and `/tmp`) has less than `check_min_free_mb` MiB (default 1024) free. |
| `reboot` | Only with `-e "contest_start='2026-12-08 08:00'"`: the machine booted after that time, in its own time zone. |

With `phase=after`, the `accounts` check searches the disk for files with the
UIDs of the removed accounts, as `remove-user.yml` does, and lists any it
finds per machine; rerunning `remove-user.yml` removes them. One search covers
all the removed accounts, so it reads the whole disk once, half of what
`remove-user.yml` reads; the other phases check only for processes.

`dns`, `https`, `firefox`, `time` and `reboot` are left out when there is
nothing to check. Leave out others with `-e skip=firewall,time`, e.g. during the setup
before `enable-ufw.yml` has run. The play before it checks that dnsmasq runs
on `dns_servers` and chrony on `ntp_servers`. Network probes time out after 3
seconds, so a run takes a few seconds per batch of `-f` machines, plus the
disk search with `phase=after`.

## Testing a contest day

`tests/contest-day-vm.py` boots Ubuntu in QEMU, as `tests/usb-storage-vm.py`
does, and walks one contest day through the playbooks: it creates the
accounts, unlocks `day0`, writes a contestant's files with links, a FIFO and
a mode-000 file among them, collects them with every refusal described above,
restores them, synchronizes the clock with a fake NTP server in the guest,
enables the firewall, checks each phase and removes the account. It needs the
same tools as the USB test, shares its image cache and reaches nothing outside
the machine:

```sh
python3 tests/contest-day-vm.py --ansible-playbook ~/ansible-2.19/bin/ansible-playbook
```

Ubuntu 24.04 takes about a minute and a half on Apple silicon. The test runs
on a single machine and resolves the contest names with
`setup-hosts-file.yml`, so it leaves out `setup-local-dns.yml`, the time
server's chrony, the `https` and `usb` checks and the SSH probe of the next
contestant machine.

## Keeping screens on

**Written by Claude and not verified; use with care.** It was tried only on
two machines (a locked session and the login screen), so run it with
`--limit` on one machine first.

`screen-on.yml` installs `contest-screen-on.service` on the contestant
machines. Every 5 s it asks Mutter, through each graphical session's bus, how
long the session has had no input, and past 15 s it moves a virtual mouse
named `contest-screen-on` 1 px right and back. So no screen goes dark: not an
open session, not a locked one, not the login screen. A session in use gets
no extra input, and nothing is unlocked; a locked GNOME session shows a mostly
black screen with the clock.

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/screen-on.yml -f 60
ansible-playbook -i inventories/site/hosts.yml playbooks/screen-on.yml -f 60 -e state=off
```

It changes no GNOME setting, on purpose. GNOME 3.36 blanks a locked screen
and the login screen 30 s after the last input whatever `idle-delay` says, so
settings cannot keep those lit, and turning the display on through Mutter
leaves it black. Writing `idle-delay` and the idle suspend into each user's
settings also loses the values contestants chose for themselves, and
resetting them afterwards suspends at once every machine already idle past
its suspend timeout: an earlier version did that to 7 machines on 2026-12-09.
Their network cards cannot wake them (`power/wakeup` is disabled); a key on
the USB keyboard wakes them with the session intact, while holding the power
button restarts them and loses it.

`state=off` stops and removes the service, which removes the virtual mouse,
and removes the system dconf files that earlier version left behind.

## USB storage

`disable-usb-storage.yml` stops the kernel from loading `usb_storage` and
`uas`, the drivers every USB drive, USB card reader and external disk needs,
so a drive plugged in never shows up as a disk. Keyboards, mice, headsets and
printers use other drivers and keep working. The playbook unloads the drivers
at once, detaching any drive left plugged in, and checks that they refuse to
load. It also rebuilds the initramfs, which carries both drivers; otherwise a
drive plugged in while the machine boots would load them before the block
applies. The rebuild takes a minute or so per machine, so run the playbook
before the practice day.

It refuses a machine where a USB disk holds a mounted filesystem or swap:
unmount it first, and never run it on machines that boot from a USB disk.

The block does not cover phones sharing files over MTP, which does not go
through these drivers, SD card slots built into the machine, which most
laptops connect over PCI rather than USB, or root, who can load the drivers
by hand, so contest accounts must not have `sudo`. Collect phones at the
door.

To allow USB storage again, run `enable-usb-storage.yml`. It removes the
block and loads the drivers, so drives work again at once, those left plugged
in included. It then rebuilds each initramfs that still carries the block,
which would keep the drivers from loading early in the boot, as booting from
a USB disk needs. As with `disable-usb-storage.yml`, a rerun rebuilds only
the images a failed run left behind. Afterwards `check.yml` fails the `usb` check; leave it out
with `-e skip=usb`.

### Testing the block

`tests/usb-storage-vm.py` boots Ubuntu 20.04 and 24.04 in QEMU with an
emulated USB keyboard, tablet, stick and UAS disk, and checks the playbook
against what a contest machine goes through: a mounted stick, drives left
plugged in, a stick plugged in afterwards, a reboot with sticks plugged in and
a stale initramfs. It also shows that a stale initramfs really does let a
stick through at boot, so that check can fail. Then it runs
`enable-usb-storage.yml` with the drives still plugged in, again with a stale
initramfs, and reboots with all four drives.
It needs QEMU, OpenSSH and xorriso (`brew install qemu xorriso`) and downloads
each cloud image, about 600 MB, once into `tests/.cache`:

```sh
python3 tests/usb-storage-vm.py --ansible-playbook ~/ansible-2.19/bin/ansible-playbook
```

On Apple silicon each release takes about two minutes. Emulated devices
behave better than real ones, so still try the playbook on one real machine
with a drive plugged in (`--limit seat-01`) and compare
`ls /sys/bus/usb/drivers/usbhid/` before and after to see that keyboards and
mice stay bound.
