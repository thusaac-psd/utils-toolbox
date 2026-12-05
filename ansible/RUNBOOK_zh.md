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
  server 也写上。`enable-ufw.yml` 一台一台地跑，赛中再补规则很慢。
- **镜像里要有的包**：选手机上的 `ufw` 和 `systemd-timesyncd`，时间服务器上的 `chrony`。
  这些 playbook 用 apt 安装缺的包，内网没有 apt 源时会停在安装这一步。

### 执行顺序

| 顺序 | Playbook 和参数 | 说明 |
| --- | --- | --- |
| 1 | `discover.yml` | 找出连得上的机器，生成 `discovered.ini` |
| 2 | `create-accounts.yml` | 一次建好 day0–day3，全部锁定；会提示输入初始密码 |
| 3 | `install-vscode-extensions.yml -e target_user=day0` | 可选。要跑的话 day0–day3 各跑一次；这是唯一要外网的一步，必须在开防火墙前 |
| 4 | `setup-hosts-file.yml` | 把 `contest_dns_records` 写进 `/etc/hosts`。和 `setup-local-dns.yml` 二选一 |
| 5 | `setup-ca.yml` | 只在用仓库自建 CA 签证书时才跑，见[待办](#还没有-playbook-覆盖的) |
| 6 | `sync-time.yml` | 先把时间服务器的时钟对准再跑 |
| 7 | `disable-usb-storage.yml`、`disable-bluetooth.yml` | 前者要重建 initramfs，每台约一分钟 |
| 8 | `enable-ufw.yml` | 最后开。遇到第一台失败就整体停下，所以只对连得上的机器跑（见下） |
| 9 | `check.yml -f 50 -e phase=setup` | 全部通过才算 setup 完成 |

第 8 步的完整命令：

```sh
ansible-playbook -i inventories/site/hosts.yml -i discovered.ini playbooks/enable-ufw.yml --limit 'contestants:&reachable'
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
| 换到备用机 | 见下面的命令；换座记录（旧机 → 新机）手记 |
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

### 结束

1. 锁定账号、踢下线、杀进程。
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
- 确认两件测试里没覆盖的事：时间服务器上的 chrony 在正常提供时间；真实浏览器打开比赛
  网站不报证书警告。

## 三、整体 teardown（Day 3 之后）

Day 3 的结束流程跑完后，`check.yml -f 50 -e phase=after -e account=day3` 应显示四个账号
全部删除。机器是自己的，防火墙、USB、hosts、CA 都不用还原。备份好 `collected/`；用了
自建 CA 的话还有 `pki/`。

## 这次用不到的

- `setup-netrc.yml`、`configure-judgehost.yml`：DOMjudge 专用。
- `enable-usb-storage.yml`：撤销 `disable-usb-storage.yml`，只在赛后要恢复 U 盘时才用。
- `setup-local-dns.yml`：只在改用 DNS 服务器解析时才需要，不要和 `setup-hosts-file.yml`
  同时用。

## 还没有 playbook 覆盖的

- **CMS 机器的健康检查**：central server、web server 和 judge worker 目前只能靠
  `discover.yml` 看 SSH 通不通，`check.yml` 不查它们。把它们放进 `judgehosts` 组，
  `sync-time.yml`、`setup-hosts-file.yml`、`setup-ca.yml` 会顺带覆盖；时间服务器本身不要
  放进去，否则它的 chrony 会被 systemd-timesyncd 换掉。
- **`cms.ac` 的证书（待定）**：现有的自签名证书里没有 `cms.ac` 这个名字，选手访问
  `https://cms.ac` 会报证书无效。要么重签一张带 `cms.ac` 的，要么把 `contest_domain`
  设成 `cms.ac`、把入口机器放进 `https_servers` 并设 `tls_server_names: [cms.ac]`，用
  `setup-ca.yml` 签发。
- **手机数据线和热点**：`disable-usb-storage.yml` 挡不住 MTP、iPhone 和 USB 网络共享；
  防火墙规则也没有限定网卡，挡不住连手机热点。目前只能靠收手机和监考。
