# Contest operations runbook

A four-day OI contest: day0 is the practice session and day1–day3 are the
contest days. Judging runs on CMS, and there are more contestant machines than
contestants, with the extra ones kept as spares. This document lists, in order,
which playbooks to run in each phase; see [README.md](README.md) for each
playbook's parameters and details.

Run every command from this directory (`ansible/`). The tables give only the
playbook and its parameters; prefix each with
`ansible-playbook -i inventories/site/hosts.yml playbooks/`. Commands in code
blocks are complete. If any machine runs Ubuntu 20.04, use the
`ansible-playbook` from ansible-core 2.19; see
[Controller version](README.md#controller-version) in the README.

## 1. Overall setup (1–2 days before the practice day)

Do this on every contestant machine, spares included.

### Prepare the inventory

Copy `inventories/example` to `inventories/site`, then set up:

- **Groups**: put every contestant machine in `contestants` and the time server
  in `ntp_servers`. Machine names (seat numbers or IPs) must not change during
  the four days: collected files are archived under them, and `--limit` uses
  them to pick machines.
- **Variables**: `contest_accounts` (day0–day3, with fixed UIDs),
  `ufw_management_network`, `ufw_outbound_rules`, `contest_dns_records`
  (`cms.ac` points to the CMS entry address), `contest_ntp_server`.
- **Write the whole firewall allowlist up front**: port 443 on every web server
  and UDP 123 on the time server, spare web servers included. Adding a rule
  during the contest means rerunning `enable-ufw.yml`, which resets every
  machine's firewall.
- **Packages the image must include**: `ufw` and `systemd-timesyncd` on the
  contestant machines, `chrony` on the time server. These playbooks install
  missing packages with apt, and stop at that step if the internal network has
  no apt mirror.

### Order

| Step | Playbook and parameters | Notes |
| --- | --- | --- |
| 1 | `discover.yml` | Finds the machines it can reach and writes `discovered.ini` |
| 2 | `create-accounts.yml` | Creates day0–day3 in one go, all locked; prompts for the initial password |
| 3 | `install-vscode-extensions.yml -e target_user=day0` | Optional. If you run it, run it once each for day0–day3; it is the only step that needs Internet access, so it must come before the firewall |
| 4 | `setup-hosts-file.yml` | Writes `contest_dns_records` into `/etc/hosts`. Use either this or `setup-local-dns.yml`, not both |
| 5 | `send-file.yml`, `run-command.yml` | Make the contestant machines trust the CA of the `cms.ac` certificate. Sign the certificate by hand with openssl first; see [Certificate for `cms.ac`](#certificate-for-cmsac) |
| 6 | `sync-time.yml` | Set the time server's clock right before running it |
| 7 | `disable-usb-storage.yml`, `disable-bluetooth.yml` | The first rebuilds the initramfs, about a minute per machine |
| 8 | `enable-ufw.yml` | Run it last. It does one machine first and stops everything if that one fails, then the rest in parallel; run it only on reachable machines (see below) |
| 9 | `check.yml -f 50 -e phase=setup` | Setup is done only when every check passes |

The full command for step 8:

```sh
ansible-playbook -i inventories/site/hosts.yml -i discovered.ini playbooks/enable-ufw.yml --limit 'contestants:&reachable' -f 50
```

## 2. The daily cycle

The steps below use day1 as the example; on other days substitute that day's
account name. day0 has no previous day, so skip step 1 of "Before the contest".

### Before the contest (the night before or that morning)

1. If the previous day's account is still there, remove it and check.
2. Set a new password for the day's account. All four accounts start with the
   same password, so change it every day.
3. Find the reachable machines again, then run the pre-contest check.

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml -e user_to_remove=day0
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=after -e account=day0
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml -e op=password -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/discover.yml
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=before -e account=day1
```

### Contest start

1. Unlock the day's account about 5 minutes before the start. Read the summary
   line at the end, and rerun with `--limit` on any machines still locked.
2. Announce the password when the contest starts.
3. Run the during-contest check. Given the start time, it flags machines that
   rebooted after the start; you can run it as often as you like during the
   contest.

```sh
ansible-playbook -i inventories/site/hosts.yml -i discovered.ini playbooks/account-control.yml --limit 'contestants:&reachable' -f 100 -e op=unlock -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=during -e account=day1 -e "contest_start='YYYY-MM-DD HH:MM'"
```

### Incidents during the contest

| Situation | Action |
| --- | --- |
| Can't log in on a machine | `account-control.yml --limit seat-017 -e op=status`, then `-e op=unlock -e account=day1` |
| Machine frozen or fork bomb | On that machine, `-e op=logout` first, then `-e op=unlock` |
| Rule violation or leaving early | `--limit` with `-e op=lock` or `-e op=logout` |
| Move to a spare machine | See the commands below, which end by clearing the old machine; record the move (old machine → new machine) by hand |
| A web server changes address | Update `contest_dns_records` and rerun `setup-hosts-file.yml` on all contestant machines; the new address must already be on the firewall allowlist |
| Send errata or extra files | `send-file.yml -e dest_owner=day1` |
| Run a one-off command | `run-command.yml` |
| Open the network for one machine for a while | `disable-ufw.yml --limit seat-017`, then `enable-ufw.yml --limit seat-017` when done |
| Extra time | Just run `-e op=logout` later |

Moving a contestant: collect the files from the old machine, seat-017, and
restore them on the spare, seat-140.

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/collect-files.yml --limit seat-017 -e live=true -e src_path=/home/day1/contest -e dest_dir=collected/day1-moves
ansible-playbook -i inventories/site/hosts.yml playbooks/restore-files.yml --limit seat-140 -e account=day1 -e src_path=/home/day1/contest -e archive=collected/day1-moves/seat-017.tar.gz
```

Then clear the old machine: log `day1` out there and remove it with every
file it owns, its home directory and the files it left in `/tmp` included.
Both commands must carry `--limit`: without it, the logout ends the contest
on every machine. `remove-user.yml` refuses to start until the logout has run.

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml --limit seat-017 -e op=logout -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml --limit seat-017 -e user_to_remove=day1
```

Leave the old machine unused for the rest of the day. The during-contest check
reports `day1 is missing` on it, and at the end of the day its collection
fails with `day1 does not exist here`; its files are in `collected/day1-moves`
and on the new machine. From the next day on it needs nothing more.

### Contest end

1. Lock the account, log it out and kill its processes. Read the summary
   line at the end: a machine it could not reach is still unlocked, and its
   contestant can keep working offline. Reconnect it and rerun with
   `--limit`. Until then, collecting refuses that machine, and removing the
   account stops on every machine, removing nothing, while it is still
   unlocked on any of them.
2. Collect the files. Set `src_path` to the directory you actually collect.
   Check the summary for machines that failed or where the path was missing; a
   rerun only fills the gaps.
3. Back up `collected/day1` somewhere other than the control machine.
4. Remove the account and every file it owns, then check. Step 4 can also wait
   until before the next day's contest.

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml -e op=logout -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/collect-files.yml -f 50 -e account=day1 -e src_path=/home/day1/contest -e dest_dir=collected/day1
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml -e user_to_remove=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=after -e account=day1
```

### Day 0 doubles as an operations rehearsal

- Note how long unlocking, collecting and removing accounts take across all
  machines; if unlocking is too slow, raise `-f`.
- Do one real seat move.
- Confirm one thing the tests don't cover: a real browser opens the contest
  site without a certificate warning. Whether chrony on the time server
  actually serves time, the `time` check of `check.yml` confirms by asking it
  from every machine.

## 3. Overall teardown (after day 3)

Once the end-of-contest steps for day 3 have run,
`check.yml -f 50 -e phase=after -e account=day3` should show all four accounts
removed. The machines are our own, so the firewall, USB, hosts file and CA
changes need no undoing. Back up `collected/` and `pki/`, which holds the
private key of the `cms.ac` CA.

## Not needed this time

- `setup-netrc.yml`, `configure-judgehost.yml`: DOMjudge only.
- `setup-ca.yml`: the `cms.ac` certificate is signed by hand this time; see
  [Certificate for `cms.ac`](#certificate-for-cmsac).
- `enable-usb-storage.yml`: undoes `disable-usb-storage.yml`; needed only to
  let USB drives work again after the contest.
- `setup-local-dns.yml`: needed only if you switch to resolving names with a
  DNS server; don't use it together with `setup-hosts-file.yml`.

## Not yet covered by a playbook

- **Certificate for `cms.ac` (signed by hand)**: sign it with openssl if there
  is none yet, or use the one you have; see
  [Certificate for `cms.ac`](#certificate-for-cmsac). Either way,
  `send-file.yml` and `run-command.yml` make the contestant machines trust the
  CA, and installing it on the web servers has no playbook and is done by hand.
- **Phone cables and hotspots**: `disable-usb-storage.yml` doesn't block MTP,
  iPhones or USB tethering, and the firewall rules aren't tied to a network
  interface, so they don't stop a phone hotspot either. For now the only
  safeguard is collecting phones and proctoring.

## Certificate for `cms.ac`

The current self-signed certificate doesn't include the name `cms.ac`, so
contestants opening `https://cms.ac` get an invalid-certificate error. This
time the certificate is signed by hand with openssl rather than with
`setup-ca.yml`; step 5 of the overall setup follows this section. Its files
all live in `pki/cms.ac/`, which Git ignores; back it up after the contest.

**If there is no certificate yet**, sign a CA that can only sign for `cms.ac`,
then use it to sign a certificate for `cms.ac`, valid for 397 days. The
LibreSSL that comes with macOS, OpenSSL 1.1.1 (Ubuntu 20.04) and OpenSSL 3 all
work:

```sh
mkdir -p pki/cms.ac
(
  set -e
  cd pki/cms.ac
  umask 077
  printf '%s\n' '[req]' distinguished_name=dn x509_extensions=ca '[dn]' '[ca]' basicConstraints=critical,CA:TRUE,pathlen:0 keyUsage=critical,keyCertSign,cRLSign 'nameConstraints=critical,permitted;DNS:cms.ac' subjectKeyIdentifier=hash > ca.cnf
  openssl req -x509 -config ca.cnf -newkey rsa:3072 -nodes -days 3650 -keyout ca.key -out ca.crt -subj '/CN=Contest CA for cms.ac'
  openssl req -new -newkey rsa:2048 -nodes -keyout server.key -out server.csr -subj '/CN=cms.ac'
  printf '%s\n' basicConstraints=CA:FALSE extendedKeyUsage=serverAuth subjectAltName=DNS:cms.ac subjectKeyIdentifier=hash authorityKeyIdentifier=keyid > server.ext
  openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 397 -extfile server.ext -out server.crt
  chmod 644 ca.crt server.crt
)
```

The CA carries a name constraint, so contestant machines that trust it trust
it for `cms.ac` only, and even a leaked `ca.key` cannot pass for another site.
`ca.cnf` replaces openssl's own configuration file, whose CA extensions
OpenSSL 1.1.1 would otherwise add a second time, giving a CA nothing
accepts.

**If you already have a certificate**, skip the signing: save the certificate
with `cms.ac` on it, its private key and the certificate of the CA that signed
it as `server.crt`, `server.key` and `ca.crt` in `pki/cms.ac/`, with any
intermediate certificate appended to `server.crt`. If all you have is a single
self-signed certificate that is not itself a CA, browsers may not accept it;
sign a new one as above.

From here on both cases are the same:

1. **Install it on the web servers**: no playbook does this (`send-file.yml`
   only sends to contestant machines), so do it by hand. Copy `server.crt` and
   `server.key` to every web server `cms.ac` points to, spares included, for
   example into `/etc/ssl/cms.ac/`, with the key at mode 600. With nginx:

   ```nginx
   ssl_certificate     /etc/ssl/cms.ac/server.crt;
   ssl_certificate_key /etc/ssl/cms.ac/server.key;
   ```

   Reload with `systemctl reload nginx` once `nginx -t` passes.
2. **Make the contestant machines trust the CA**: the system trust store
   covers curl and `check.yml`, but Firefox and Chrome don't read it, so each
   needs its own copy. First write the two browser policy files on the
   controller:

   ```sh
   printf '{"policies": {"Certificates": {"Install": ["/etc/firefox/policies/cms-ac-ca.crt"]}}}\n' > pki/cms.ac/firefox-policies.json
   printf '{"CACertificatesWithConstraints": [{"certificate": "%s", "constraints": {"permitted_dns_names": ["cms.ac"]}}]}\n' "$(openssl x509 -in pki/cms.ac/ca.crt -outform DER | base64 | tr -d '\n')" > pki/cms.ac/chrome-policy.json
   ```

   Then send everything to the contestant machines and update the system
   trust store last:

   ```sh
   ansible-playbook -i inventories/site/hosts.yml playbooks/run-command.yml -e "command_to_run='mkdir -p /etc/firefox/policies /etc/opt/chrome/policies/managed'"
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/ca.crt" -e dest_file=/usr/local/share/ca-certificates/cms-ac-ca.crt -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/ca.crt" -e dest_file=/etc/firefox/policies/cms-ac-ca.crt -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/firefox-policies.json" -e dest_file=/etc/firefox/policies/policies.json -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/chrome-policy.json" -e dest_file=/etc/opt/chrome/policies/managed/cms-ac-ca.json -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/run-command.yml -e command_to_run=update-ca-certificates
   ```

   This replaces `policies.json` whole; if the image already has Firefox
   policies, merge `Certificates` into them before sending. Browsers that are
   already open must be restarted to pick the CA up.
3. **Check**: put these web servers in `https_servers` in the inventory with
   `tls_server_names: [cms.ac]`, and the `https` check of `check.yml` in step 9
   of the overall setup connects to `https://cms.ac` from every contestant
   machine through the system trust store. `check.yml` only reads that
   variable and never logs in to the web servers. Open the site in a real
   browser on day 0 as well.
