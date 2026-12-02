# AstrBot 陪它玩 · 公网游戏中继

让运行在家中或内网的 AstrBot 把网页游戏邀请发到公网。玩家访问云端的 HTTPS 地址，本地「陪它玩」主动建立 WebSocket 连接接收游戏请求。游戏状态、聊天和模型配置由本地 AstrBot 管理。每个中继实例接入一个 AstrBot。

[AstrBot 陪它玩插件](https://github.com/1972124398/astrbot_plugin_play_together) · [插件兼容性和配置](https://github.com/1972124398/astrbot_plugin_play_together/blob/main/docs/RELAY.md) · [中继版本](https://github.com/1972124398/astrbot-play-together-relay/releases)

## 部署前确认

- **运行 AstrBot 的电脑**安装支持网页中继的「陪它玩」插件，要求 **0.8.0 或更新的兼容版本**，且配置页中有 `web_relay_url` 和 `web_relay_key`。请先核对[插件仓库的发布状态](https://github.com/1972124398/astrbot_plugin_play_together/blob/main/docs/RELAY.md)。
- **云服务器**运行本仓库，需要 Linux、systemd、Python 3.10+、`venv` 和 `sudo` 权限。使用公网 HTTPS 时，准备一个解析到云服务器的域名，或已有受信任 IP 证书的 HTTPS 入口。
- 本地 AstrBot 只需能主动访问云端 HTTPS。本地路由器无需做端口映射。

## 1. 安装云端中继

以下命令适用于 Ubuntu / Debian，云安全组的 TCP `8787` 可以保持关闭。其他发行版请用各自的包管理器安装 Git、Python 和 `venv`。

```bash
sudo apt update
sudo apt install -y git python3 python3-venv curl
git clone --branch v1.2.0 https://github.com/1972124398/astrbot-play-together-relay.git
cd astrbot-play-together-relay
sudo bash install.sh
curl -fsS http://127.0.0.1:8787/health
```

安装器把服务放到 `/opt/astrbot-play-together-relay`，生成随机中继密钥，并启用 `play-together-relay` 的开机启动。`{"ok":true,"astrbot_connected":false}` 表示中继已启动，正在等待本地插件连接。首次安装后，从服务器终端读取 `PLAY_RELAY_KEY`，稍后填入 AstrBot。

```bash
sudo grep '^PLAY_RELAY_KEY=' /opt/astrbot-play-together-relay/relay.env
```

把密钥作为凭据保管，避免提交 `relay.env` 或把密钥贴到日志、截图和 Issue。

## 2. 配置公网 HTTPS

将 `/opt/astrbot-play-together-relay/relay.env` 中的 `PLAY_RELAY_HOST` 改为 `127.0.0.1`，然后重启 `sudo systemctl restart play-together-relay`。保持中继端口 `8787` 仅供同机反向代理访问。下面以 `play.example.com` 为例，请换成你自己的域名。

### Caddy 和独立域名

先将域名的 A 记录指向服务器公网 IPv4，只在服务器有可用公网 IPv6 时添加 AAAA 记录。云安全组与主机防火墙放行 TCP `80` 和 `443`。安装 Caddy 后，将下面的站点块加入配置，验证并重载。[安装 Caddy](https://caddyserver.com/docs/install)

```caddyfile
play.example.com {
    reverse_proxy 127.0.0.1:8787
}
```

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
curl -fsS https://play.example.com/health
```

Caddy 会为公网域名申请并续期证书，也会处理 WebSocket 升级。[Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https) · [Caddy 反向代理](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

### 已有 Nginx 站点时使用 `/play/`

把下面的配置加入已有 HTTPS 证书的 `server` 块。`proxy_pass` 的末尾斜线用于去掉 `/play/` 前缀，公网检查地址是 `https://play.example.com/play/health`。插件的 `web_relay_url` 填 `https://play.example.com/play`。

```nginx
location = /play {
    return 308 /play/;
}

location ^~ /play/ {
    proxy_pass http://127.0.0.1:8787/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 240s;
    proxy_buffering off;
}
```

```bash
sudo nginx -t && sudo systemctl reload nginx
curl -fsS https://play.example.com/play/health
```

证书必须覆盖访问入口使用的域名或 IP，并配置自动续期。仅有公网 IP 时，可用 Certbot 5.4+ 通过 webroot 申请短期 IP 证书，并用 Nginx 加载证书。[Nginx WebSocket 代理](https://nginx.org/en/docs/http/websocket.html) · [Let’s Encrypt IP 证书](https://letsencrypt.org/2026/03/11/shorter-certs-certbot/)

## 3. 配置本地插件并验证

在 AstrBot 的「插件 → 陪它玩 → 配置」打开网页游戏，填写公网 HTTPS 入口和云端生成的中继密钥，保存后重载插件。下面以独立域名为例。[插件侧配置说明](https://github.com/1972124398/astrbot_plugin_play_together/blob/main/docs/RELAY.md)

```json
{
  "web_enabled": true,
  "web_host": "127.0.0.1",
  "web_port": 8765,
  "web_relay_url": "https://play.example.com",
  "web_relay_key": "替换为云端生成的中继密钥"
}
```

1. 从运行 AstrBot 的电脑访问 HTTPS 的 `/health`，有反代前缀时访问 `/play/health`。看到 `astrbot_connected: true` 即表示插件已接入。
2. 在聊天里说“来一局五子棋”，从手机打开插件发来的**完整邀请链接**。邀请中的房间凭证用于入局。
3. 保持本地 AstrBot 运行。短暂断网或中继重启后，插件会尝试重连。

## 小游戏接口兼容性

现有插件继续使用 `/`、`/assets/`、`/api/session`、`/api/state` 和 `/api/action`。新游戏如果复用这些接口，只需更新插件。插件 0.10.3 与中继 1.2.0 起支持 `/api/games/<game>/<resource>`，中继按路径前缀转发。插件通过已鉴权的 WebSocket 握手头 `X-Play-Relay-Game-API: 1` 声明支持该前缀。中继也接受未声明能力的旧插件，新插件连接旧中继时仍可使用原有接口。

小游戏 API 使用 `play_room` 房间会话，支持 `GET`、`HEAD`、`POST`、`PUT`、`PATCH` 和 `DELETE`。中继保留查询参数、请求内容类型、范围与条件请求头，并传递响应状态及相应的 HTTP 元数据。单次请求体上限为 32 KiB，WebSocket 消息上限为 16 MiB（包括 Base64 和 JSON 开销）。目前采用有大小限制的 HTTP 请求和响应，适用于回合制、轮询、小型二进制数据和静态资源。

## 更新与排查

- **更新**：在克隆目录运行 `git fetch --tags origin`，切换到所需发布标签，再运行 `sudo bash install.sh`。安装器保留 `/opt/astrbot-play-together-relay/relay.env`。迁移服务器时可通过安全渠道备份该文件，保留原密钥可以让本地插件重新连回同一个 HTTPS 入口。
- **服务器本机健康检查失败**：用 `sudo systemctl status play-together-relay` 和 `sudo journalctl -u play-together-relay -n 50 --no-pager` 查看状态。
- **公网返回 502、404 或连不上**：检查反代、HTTPS 证书、安全组和防火墙。使用 `/play/` 时，同时检查插件地址、代理路径和 `proxy_pass` 的末尾斜线。
- **`astrbot_connected` 一直为 `false`**：检查插件版本、网页开关、中继 URL、两端密钥和 AstrBot 日志。确认反代允许 WebSocket 升级，并且只有一个 AstrBot 使用这个实例。
- **手机能访问但无法入局**：回聊天里打开完整邀请链接。健康检查只反映连接状态，无法替代一次真实的邀请测试。

采用 [0BSD 许可证](LICENSE)。
