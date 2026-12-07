# 比赛运维流程

四天的 OI 比赛：day0 试机，day1–day3 正赛，测评用 CMS，选手机比选手多装一批备用机。
本文按时间顺序列出每个阶段要跑哪些 playbook；每个 playbook 的参数和细节见
[README.md](README.md)。

所有命令在本目录（`ansible/`）下执行。表格里只写 playbook 和参数，前面都要加
`ansible-playbook -i inventories/site/hosts.yml playbooks/`；代码块里的命令是完整的。
有 Ubuntu 20.04 的机器时，`ansible-playbook` 要用 ansible-core 2.19 的那一个，见 README
的 Controller version 一节。

## 一、整体 setup（试机日前 1–2 天）

所有选手机都要做，备用机也一样。

### 准备 inventory

从 `inventories/example` 复制出 `inventories/site`，然后：

- **分组**：全部选手机进 `contestants`，时间服务器进 `ntp_servers`。机器名（座位号或 IP）
  四天内不能改，收卷按它存档，`--limit` 也靠它定位。
- **变量**：`contest_accounts`（day0–day3，固定 UID）、`ufw_management_network`、
  `ufw_outbound_rules`、`contest_dns_records`（`cms.ac` 指向 CMS 的入口地址）、
  `contest_ntp_server`。
- **防火墙白名单一次写全**：每台 web server 的 443、时间服务器的 UDP 123，备用的 web
  server 也写上。赛中补规则要重跑 `enable-ufw.yml`，会重置每台的防火墙。
- **镜像里要有的包**：选手机上的 `ufw` 和 `systemd-timesyncd`，时间服务器上的 `chrony`。
  这些 playbook 用 apt 安装缺的包，内网没有 apt 源时会停在安装这一步。

### 执行顺序

| 顺序 | Playbook 和参数 | 说明 |
| --- | --- | --- |
| 1 | `discover.yml` | 找出连得上的机器，生成 `discovered.ini` |
| 2 | `create-accounts.yml` | 一次建好 day0–day3，全部锁定；会提示输入初始密码 |
| 3 | `install-vscode-extensions.yml -e target_user=day0` | 可选。要跑的话 day0–day3 各跑一次；这是唯一要外网的一步，必须在开防火墙前 |
| 4 | `setup-hosts-file.yml` | 把 `contest_dns_records` 写进 `/etc/hosts`。和 `setup-local-dns.yml` 二选一 |
| 5 | `send-file.yml`、`run-command.yml` | 让选手机信任 `cms.ac` 证书的 CA。证书先用 openssl 手动签发，见[`cms.ac` 的证书](#cmsac-的证书) |
| 6 | `sync-time.yml` | 先把时间服务器的时钟对准再跑 |
| 7 | `disable-usb-storage.yml`、`disable-bluetooth.yml` | 前者要重建 initramfs，每台约一分钟 |
| 8 | `enable-ufw.yml` | 最后开。先单独开一台，这台失败就整体停下；之后其余机器并行。只对连得上的机器跑（见下） |
| 9 | `check.yml -f 50 -e phase=setup` | 全部通过才算 setup 完成 |

第 8 步的完整命令：

```sh
ansible-playbook -i inventories/site/hosts.yml -i discovered.ini playbooks/enable-ufw.yml --limit 'contestants:&reachable' -f 50
```

## 二、每天的循环

下面以 day1 为例，其他天替换账号名；day0 没有"前一天"，跳过赛前第 1 步。

### 赛前（前一晚或当天早上）

1. 前一天的账号还没删的话，先删掉并确认。
2. 给当天的账号设新密码。四个账号的初始密码相同，所以每天都要换。
3. 重新找一遍连得上的机器，再做赛前检查。

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml -e user_to_remove=day0
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=after -e account=day0
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml -e op=password -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/discover.yml
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=before -e account=day1
```

### 开赛

1. 开赛前约 5 分钟解锁当天的账号。看最后的汇总行，对仍然锁着的机器加 `--limit` 重跑。
2. 开赛时公布密码。
3. 跑赛中检查。带上开赛时间后，开赛后重启过的机器会被标出来；赛中可以反复跑。

```sh
ansible-playbook -i inventories/site/hosts.yml -i discovered.ini playbooks/account-control.yml --limit 'contestants:&reachable' -f 100 -e op=unlock -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=during -e account=day1 -e "contest_start='YYYY-MM-DD HH:MM'"
```

### 赛中突发

| 情况 | 处置 |
| --- | --- |
| 某台登不进 | `account-control.yml --limit seat-017 -e op=status`，再 `-e op=unlock -e account=day1` |
| 卡死或 fork bomb | 对这台先 `-e op=logout` 再 `-e op=unlock` |
| 违规或提前离场 | `--limit` 加 `-e op=lock` 或 `-e op=logout` |
| 换到备用机 | 见下面的命令，最后清空旧机；换座记录（旧机 → 新机）手记 |
| web server 换地址 | 改 `contest_dns_records`，对全部选手机重跑 `setup-hosts-file.yml`；新地址要已在防火墙白名单里 |
| 发勘误或补充文件 | `send-file.yml -e dest_owner=day1` |
| 临时执行命令 | `run-command.yml` |
| 临时给某台开网 | `disable-ufw.yml --limit seat-017`，处理完再 `enable-ufw.yml --limit seat-017` |
| 延时 | 晚一点 `-e op=logout` 即可 |

换座：从旧机 seat-017 收走文件，恢复到备用机 seat-140。

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/collect-files.yml --limit seat-017 -e live=true -e src_path=/home/day1/contest -e dest_dir=collected/day1-moves
ansible-playbook -i inventories/site/hosts.yml playbooks/restore-files.yml --limit seat-140 -e account=day1 -e src_path=/home/day1/contest -e archive=collected/day1-moves/seat-017.tar.gz
```

然后清空旧机：在旧机上让 `day1` 下线，再删掉这个账号和它名下的所有文件，家目录和留在 `/tmp`
里的文件都在内。两条命令都必须带 `--limit`，不带的话登出会结束所有机器上的比赛。没先登出时
`remove-user.yml` 会拒绝执行。

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml --limit seat-017 -e op=logout -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml --limit seat-017 -e user_to_remove=day1
```

旧机当天不再使用。赛中检查会对它报 `day1 is missing`，当天收卷时它会失败并提示
`day1 does not exist here`；它的文件在 `collected/day1-moves` 和新机上。从第二天起不用再做什么。

### 结束

1. 锁定账号、踢下线、杀进程。看最后的汇总行：没连上的机器仍是解锁状态，选手断网也能继续写。
   接回网络后加 `--limit` 重跑。在此之前，收卷会拒绝这台机器；删号只要有一台机器上的账号还没锁，
   就会在所有机器上停下，什么都不删。
2. 收卷。`src_path` 按实际的收卷目录填。看汇总里失败和路径缺失的机器；重跑只补缺的。
3. 把 `collected/day1` 备份到控制机以外的地方。
4. 删除账号和它名下的所有文件，再确认。第 4 步也可以留到第二天赛前做。

```sh
ansible-playbook -i inventories/site/hosts.yml playbooks/account-control.yml -e op=logout -e account=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/collect-files.yml -f 50 -e account=day1 -e src_path=/home/day1/contest -e dest_dir=collected/day1
ansible-playbook -i inventories/site/hosts.yml playbooks/remove-user.yml -e user_to_remove=day1
ansible-playbook -i inventories/site/hosts.yml playbooks/check.yml -f 50 -e phase=after -e account=day1
```

### Day 0 同时是运维彩排

- 记下解锁、收卷、删号跑完全部机器各要多久，解锁太慢就调高 `-f`。
- 实际演练一次换座。
- 确认一件测试里没覆盖的事：真实浏览器打开比赛网站不报证书警告。时间服务器上的 chrony
  是否在正常提供时间，由 `check.yml` 的 `time` 检查从每台机器直接询问来确认。

## 三、整体 teardown（Day 3 之后）

Day 3 的结束流程跑完后，`check.yml -f 50 -e phase=after -e account=day3` 应显示四个账号
全部删除。机器是自己的，防火墙、USB、hosts、CA 都不用还原。备份好 `collected/` 和
`pki/`，后者里有 `cms.ac` 的 CA 私钥。

## 这次用不到的

- `setup-netrc.yml`、`configure-judgehost.yml`：DOMjudge 专用。
- `setup-ca.yml`：`cms.ac` 的证书这次手动签发，见[`cms.ac` 的证书](#cmsac-的证书)。
- `enable-usb-storage.yml`：撤销 `disable-usb-storage.yml`，只在赛后要恢复 U 盘时才用。
- `setup-local-dns.yml`：只在改用 DNS 服务器解析时才需要，不要和 `setup-hosts-file.yml`
  同时用。

## 还没有 playbook 覆盖的

- **`cms.ac` 的证书（手动签发）**：还没有证书时用 openssl 签发，已有证书时直接用，步骤见
  [`cms.ac` 的证书](#cmsac-的证书)。之后两种情况一样：让选手机信任 CA 用 `send-file.yml` 和
  `run-command.yml`；装到 web server 没有 playbook，要手动做。
- **手机数据线和热点**：`disable-usb-storage.yml` 挡不住 MTP、iPhone 和 USB 网络共享；
  防火墙规则也没有限定网卡，挡不住连手机热点。目前只能靠收手机和监考。

## `cms.ac` 的证书

现有的自签名证书里没有 `cms.ac` 这个名字，选手访问 `https://cms.ac` 会报证书无效，所以这次
用 openssl 手动签发，不用 `setup-ca.yml`；整体 setup 的第 5 步按这里做。相关文件都放在
`pki/cms.ac/`，它不进 Git，赛后要备份。

**还没有证书时**，先签一个只能给 `cms.ac` 签名的 CA，再用它签 `cms.ac` 的证书（有效期
397 天）。macOS 自带的 LibreSSL、OpenSSL 1.1.1（Ubuntu 20.04）和 OpenSSL 3 都可以：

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

CA 带名字约束，选手机信任它也只会信任 `cms.ac`，`ca.key` 泄露了也冒充不了别的网站。
`ca.cnf` 代替 openssl 自己的配置文件；用默认配置时 OpenSSL 1.1.1 会把 CA 扩展再加一遍，
签出来的 CA 谁都不认。

**已经有证书时**，跳过签发：把带 `cms.ac` 的证书、它的私钥和签发它的 CA 证书分别存成
`pki/cms.ac/` 下的 `server.crt`、`server.key` 和 `ca.crt`；有中间证书的话接在
`server.crt` 后面。手里只有一张自签名证书、本身不是 CA 的话，浏览器不一定认，按“还没有
证书”重签。

之后两种情况一样：

1. **装到 web server**：没有 playbook 做这一步（`send-file.yml` 只发选手机），要手动做。
   把 `server.crt` 和 `server.key` 拷到 `cms.ac` 指向的每台 web server，备用的也装上，
   比如放在 `/etc/ssl/cms.ac/`，私钥权限 600。以 nginx 为例：

   ```nginx
   ssl_certificate     /etc/ssl/cms.ac/server.crt;
   ssl_certificate_key /etc/ssl/cms.ac/server.key;
   ```

   `nginx -t` 通过后 `systemctl reload nginx`。
2. **让选手机信任 CA**：系统信任库管 curl 和 `check.yml`，Firefox 和 Chrome 不读它，要
   各装一份。先在控制机上生成两个浏览器的策略文件：

   ```sh
   printf '{"policies": {"Certificates": {"Install": ["/etc/firefox/policies/cms-ac-ca.crt"]}}}\n' > pki/cms.ac/firefox-policies.json
   printf '{"CACertificatesWithConstraints": [{"certificate": "%s", "constraints": {"permitted_dns_names": ["cms.ac"]}}]}\n' "$(openssl x509 -in pki/cms.ac/ca.crt -outform DER | base64 | tr -d '\n')" > pki/cms.ac/chrome-policy.json
   ```

   再分发到选手机，最后更新系统信任库：

   ```sh
   ansible-playbook -i inventories/site/hosts.yml playbooks/run-command.yml -e "command_to_run='mkdir -p /etc/firefox/policies /etc/opt/chrome/policies/managed'"
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/ca.crt" -e dest_file=/usr/local/share/ca-certificates/cms-ac-ca.crt -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/ca.crt" -e dest_file=/etc/firefox/policies/cms-ac-ca.crt -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/firefox-policies.json" -e dest_file=/etc/firefox/policies/policies.json -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/send-file.yml -e "src_file=$PWD/pki/cms.ac/chrome-policy.json" -e dest_file=/etc/opt/chrome/policies/managed/cms-ac-ca.json -e dest_mode=0644
   ansible-playbook -i inventories/site/hosts.yml playbooks/run-command.yml -e command_to_run=update-ca-certificates
   ```

   `policies.json` 会被整个覆盖；镜像里已经有 Firefox 策略的话，先把 `Certificates`
   合并进去再发。已经打开的浏览器要重启才生效。
3. **验证**：在 inventory 里把这些 web server 放进 `https_servers` 并设
   `tls_server_names: [cms.ac]`，整体 setup 第 9 步 `check.yml` 的 `https` 检查就会从每台
   选手机用系统信任库连 `https://cms.ac`；`check.yml` 只读这个变量，不登录 web server。浏览器在 Day 0
   实际打开确认。
