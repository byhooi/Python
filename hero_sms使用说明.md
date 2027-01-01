# HeroSMS 历史号码监测

## 文件

- `D:\Documents\Github\python\hero_sms.py`：Python 3.9+，仅使用标准库，无须安装依赖。
- `D:\Documents\Github\python\hero_sms_config.example.json`：配置模板。
- `hero_sms_state.json`：首次查到的激活 ID、通知去重与付费防重复记录；运行后自动生成，不要随意删除。

## 初次设置

复制 `hero_sms_config.example.json` 为同目录的 `hero_sms_config.json`，填写 `api_key`（HeroSMS 官网账户中的 API 密钥）。也可以使用环境变量 `HERO_SMS_API_KEY`，优先于配置文件。

在本地配置中填写需要监测的 `phone`（历史号码）和 `history_date`（历史使用日期，格式 `YYYY-MM-DD`）；本文不展示实际号码和日期。`timezone_offset_hours` 默认 8，按北京时间这一天查询；如果官网日期使用其他时区，请修改。

首次根据日期和号码查历史，精确匹配号码后保存 `activationId`，以后不再翻历史。若匹配出多笔订单，会给出候选 ID；填写 `activation_id`（JSON 数字，不加引号），或者用 `service` 指定文档中的服务代码，不会擅自选择其中一笔。即使手动填写 ID，首次仍会用指定日期的历史记录核对号码，避免给其他号码付费。

密钥仅用于你自己运行脚本，不要发给助手、上传 Git 或放进定时任务提示词。状态文件不保存密钥。仓库 `.gitignore` 已忽略正式配置 `hero_sms_config.json`、默认状态及其锁文件、临时文件；示例配置保留。自定义 `--state` 文件名时，也请将其加入忽略规则。

## 网络与代理

默认 `proxy` 为 `direct`：显式直连，不读取环境变量或 Windows 系统代理。旧配置不含 `proxy` 也默认直连。曾实测公开文档直连 HTTP 200，而本地代理路径 TLS 握手失败；不代表已验证你的带密钥 API 请求。

如需使用代理，可在配置中填写 `"proxy": "system"`（读取系统/环境代理），或 `"proxy": "http://127.0.0.1:7890"`（端口按你的实际代理填写）。不支持 SOCKS 或带账号密码的代理 URL。

命令行可覆盖配置，例如：

```powershell
python "D:\Documents\Github\python\hero_sms.py" --proxy direct
```

网络错误会显示使用直连还是代理、底层异常类型和数字错误码，不打印密钥和完整请求；无论哪种模式都不会自动重试付费请求。不要关闭 TLS 证书校验。

## WorkBuddy 定时任务

建议每 **10 分钟**执行一次，避免高频请求。可直接复制下面的任务说明：

> 每 10 分钟执行 `python "D:\Documents\Github\python\hero_sms.py"`。解析标准输出的 JSON。如果 `notify` 为 true，请使用 WorkBuddy 自身支持的通知能力把 `message` 和 `phone` 通知到我的手机；如果为 false，不发送通知。不修改配置和状态文件，不调用付费接口，不追加 --reactivate。命令失败也不要立刻重试，等下一个定时周期。若命令无法执行或输出不是 JSON，请通知我任务异常。

脚本本身不直接推送到手机；手机通知依赖 WorkBuddy 的任务通知设置、客户端登录和系统通知权限。请先手动运行一次任务确认手机能收到通知。

```powershell
python "D:\Documents\Github\python\hero_sms.py"
```

输出一行 JSON，包含 `status`、`notify`、`message`、`phone`、`checked_at`。同样的结果只在首次通知，状态或报价改变时再通知。

- `AVAILABLE`：接口返回可恢复时长和价格，尚未付费，也不保证 SIM 实际在线。
- `UNAVAILABLE`：当前没有可恢复选项。
- `SIM_TEMPORARY_OFFLINE`：号码暂时离线，等待下次检查。
- `SIM_OFFLINE`：文档称号码不再可用，不能强制恢复；如持续如此可停掉任务。
- `PAYMENT_GUARD`：有付费请求记录，阻止重复付费。
- 其他状态：配置、网络、限流或 API 错误。不会自动重试。

如果机器休眠、关闭，或 WorkBuddy 未执行任务，脚本不能监测。

## 手动付费恢复（不要加入定时任务）

先检查 `AVAILABLE` 返回的时长和报价，再手动调用：

```powershell
python "D:\Documents\Github\python\hero_sms.py" --reactivate --duration 24 --max-price 2.00 --confirm-payment
```

上面的 24 小时和 2.00 **仅为命令示例**，必须根据实际选项修改。`--max-price` 单位是账户币种；脚本只核对请求前查询到的报价。**文档没有服务器锁价参数，无法保证查询之后实际扣费仍不超过上限。** 若不能接受价格变化，请使用官网人工确认。

只支持文档列出的小时数：24、72、168、336、720、1440、2160、4320。文档示例里存在 2 小时选项，但请求参数枚举未列出，因此脚本不会擅自提交 2 小时或分钟时长。

付费前先落盘 `pending` 记录；即便超时或报错也不会自动重复调用，避免第一次实际成功后重复扣费。成功后同样保留保护记录。需要再次续用时，先核对官网订单与扣费，确认没有正在处理的请求，再为下一次操作使用独立的 `--state` 文件；这会重新允许一次付费，切勿用于绕过不确定结果的保护。

异常退出可能留下 `hero_sms_state.json.lock`。只有确认没有另一个脚本进程运行后，才可手动删除锁文件。

## 依据与验证范围

依据官方公开文档 `https://hero-sms.com/docs/v1/openapi.json?locale=cn`：

- `GET /api/v1/activations/history`
- `GET /api/v1/activations/{activationId}/reactivate/options`
- `POST /api/v1/activations/{activationId}/reactivate`
- 请求头：`Authorization: ApiKey {密钥}`

本需求使用历史号码“恢复使用” `reactivate`，而非租赁会话“延长” `prolong`。脚本不购买其他号码、不自动付费、不循环抢号、不轮询验证码。

公开文档已核对；仅进行本地模拟校验，未使用真实账号或凭证请求服务器，未验证该号码是否可恢复，也未验证 WorkBuddy 手机通知链路。最终以你本机运行和官网结果为准。
