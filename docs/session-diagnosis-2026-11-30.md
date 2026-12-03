# 2026-11-30 登录会话诊断：原始日志证据与边界

## 12 月 3 日补充

11 月 29 日留下的 `logs/PAUSED` 一直阻止计划任务运行。12 月 1、2、3 日的每日程序都以暂停结果退出，未启动游戏；计划任务本身仍启用，设定为每日 07:10。配置中的自动登录和三游开关也未关闭。

暂停期间的游戏日志仍出现过重新登录：原神 12 月 2 日早晨切到密码页，之后 12 月 2 日下午、12 月 3 日又成功使用令牌；星铁 12 月 2 日 10:08 进入手机号登录页，没有保存的后续成功证据。绝区零 12 月 2 日有令牌登录与 `CloseLoginSuccess`；原神 12 月 3 日有 `EnterSceneDoneFinish`。

因此，已确认并移除的项目凭据回写、重复登录行为不能解释所有持续失效。现存 SDK 日志仍缺少最初失败的明确服务端响应，不能把任何一次令牌失效都归因为项目写坏缓存。用户要求只恢复定时，12 月 3 日不补跑游戏。

本次补充修复始终先准备已有会话、普通解析提示误判、直接读取新增风险通知。一般更新保留暂停和风险锁；这次恢复是用户明确要求后的本机维护操作，不作为更新器默认行为。

本次检查只读实际部署目录和游戏现存日志，没有启动游戏、提交登录、修改注册表或解除暂停。用户自行在 11 月 30 日 12:23 启动原神，提供了一次真实的跨夜对照。以下只记录日期、事件、行号和长度，不保存账号、UID、令牌或实际设备指纹。

## 已确认的结论

1. 原神旧的“登录态守护”确实连续四天在启动前，把新的凭据替换为同一个 1600 字节旧快照。这不是日志推测，而是 `daily.log` 明确记录的 `restored` 操作。该操作会回放旧的认证材料，应永久停用。
2. 11 月 29 日原神先进入原生 SDK 的令牌登录路径，随后 SDK 发出删除账号记录事件，再切换到密码登录。不能把这一条链描述成“未联网就因为本地解析失败掉线”。现存日志没有记录这次令牌登录的服务端响应码，无法证实服务端为什么拒绝。
3. `decode exception` / `failed to parse account list` 不是认证失败的充分证据：绝区零至少两次出现这些错误后，仍然通过原生 SDK 的令牌登录并完成登录。不能以它们单独证明“加密密钥改变”“凭据损坏”或“所有游戏都无法登录”。
4. 原神 11 月 29 日晚已实际进入世界，11 月 30 日中午使用令牌直接再次进入世界；用户确认这次没有输入密码。已经验证一次原神的跨夜保存和复用，尚不能据一次成功宣称三游长期稳定性全部验证完成。

## 原神：旧凭据回放与 11 月 29 日异常

原始 `D:\daily\logs\daily.log` 记录：

| 时间 | 行号 | 已证实操作 |
| --- | --- | --- |
| 11-26 07:10:12 | 83–84 | 保存当时 1900 字节的新值后，恢复同一个 1600 字节旧快照 |
| 11-27 10:24:44 | 180–181 | 保存当时 1804 字节的新值后，再次恢复该旧快照 |
| 11-28 07:10:01 | 504–505 | 保存当时 2008 字节的新值后，再次恢复该旧快照 |
| 11-29 07:10:01 | 587–588 | 保存当时 1900 字节的新值后，再次恢复该旧快照 |

上述四次恢复的目标文件相同；文件名中的实际指纹不在本报告中保存。长度只用于关联操作，不用于判断凭据真假或是否损坏。

原神 SDK 文件：`%USERPROFILE%\AppData\LocalLow\miHoYo\原神\logs\NativeSDK.log`。

| 11 月 29 日时间 | 来源及行号 | 事件 |
| --- | --- | --- |
| 07:10:01 | `daily.log:587–588` | 启动前回放 1600 字节旧凭据 |
| 07:10:26.964 | `NativeSDK.log:1069` | `into LoginByToken.` |
| 07:10:27.301 | `NativeSDK.log:1076` | 通知事件 `account_list_delete_account` |
| 07:10:27.305 | `NativeSDK.log:1078` | 进入 `AccountPlatAccountLoginJobber` |
| 07:10:31 | `D:\daily\logs\adl_state.log:38` | 首次采样到原神 `dl_0` 为 24 字节、伴随值为 25 字节 |
| 07:11:08.299 | `NativeSDK.log:1086` | 服务端错误 `-3254`，要求修改密码 |
| 07:25:20 | `daily.log:677` | 记录结束进程的动作，晚于本次删除账号记录 |

`-3254` 的日志原文为：“您的账号存在安全风险，请修改密码后再登录”。同类错误又出现在该文件第 1124、1147、1169、1194 行。该消息应直接中止本次后续密码尝试，而不能仅依赖短暂显示的界面文字。

顺序上的限制：最早保存的风险响应出现在删除账号记录之后，不能据它证明风险是在本项目多次密码尝试之后才产生，也不能反过来证明最初令牌失败就是这个错误码。旧快照回放是已确认的项目缺陷；服务端拒绝原因没有被这份 SDK 日志记录。

## 三游凭据变空的保留时间线

现存 `adl_state.log` 最早从 11 月 25 日开始；现存三游原生 SDK 日志最早分别从 11 月 24 日、24 日和 25 日开始。没有找到可用于重建 11 月 16–23 日首次失效的原始会话日志，不能根据后来的报错倒推出早期事实。

| 日期与时间 | 原始证据 | 事件和限制 |
| --- | --- | --- |
| 11-26 07:12:06.281 | 星铁 `MiHoYoSDK.log:129` | SDK 初始化；该会话直接进入手机号登录，没有 `LoginByToken` 记录 |
| 11-26 07:12:07 | `adl_state.log:11` | 首次保留的星铁 `dl_0` 变为 24 字节；伴随值未变 |
| 11-27 10:41:42.251 | 星铁 `MiHoYoSDK.log:237` | SDK 初始化，直接进入手机号登录 |
| 11-27 10:41:52 | `adl_state.log:18` | 星铁再次变为 24 字节；伴随值未变 |
| 11-27 10:47:39.368 | 绝区零 `NativeSDK.log:79` | SDK 初始化，直接进入手机号登录；当次没有令牌登录记录 |
| 11-27 10:47:48 | `adl_state.log:20` | 绝区零变为 24 字节 |
| 11-27 10:47:58 | `adl_state.log:21` | 绝区零又记录到 1292 字节值，不能把前一个采样当作永久失效结论 |
| 11-29 07:10:31 | `adl_state.log:38` | 原神在自己的启动阶段变空，详见上表 |
| 11-29 07:46:37 | `adl_state.log:40`、星铁 `MiHoYoSDK.log:470` | 星铁在自己的启动阶段变空；该 SDK 会话没有令牌登录记录 |
| 11-29 07:58:03 | `adl_state.log:42`、绝区零 `NativeSDK.log:168` | 绝区零在自己的启动阶段变空；该 SDK 会话没有令牌登录记录 |

三游在 11 月 29 日依次变化，并非同一时刻一起被清空。采样只能确定“何时观测到变化”，不能直接确定写入者。

## 阴性对照：本地解析错误与原生认证成功共存

绝区零历史游戏日志位于游戏安装目录下的 `ZenlessZoneZero_Data\Persistent\LogDir`。

| 会话 | managed SDK 本地报错 | 原生 SDK 令牌登录 | 后续成功证据 |
| --- | --- | --- | --- |
| 11-26 | `NAP_20261126_071424.log:17–18`，07:14:29 | `NativeSDK.log:55`，07:14:45.904 | 同一 NAP 日志 `:256`，07:15:01 `CloseLoginSuccess` |
| 11-28 | `NAP_20261128_073028.log:17–18`，07:30:34 | `NativeSDK.log:144`，07:30:51.638 | 同一 NAP 日志 `:239`，07:31:07 `CloseLoginSuccess` |
| 11-29 晚 | `NAP_20261129_192204.log:21–22`，19:22:11 | 本次通过密码路径恢复，不能算令牌复用对照 | 同一日志 `:454`，19:23:43 `CloseLoginSuccess`；`:472`，19:23:48 `EnterScene` |

星铁当前 `Player.log:77–103` 中也能定位本地调用链：`DataStorageManager:DecodeString` → `LoadString` → `AccountManager:GetAccount` → `GetCurrentAccount` → `ReportManager:GetModel` → `ReportAction`，之后出现 `TryGetValidAccountList` 失败。这是 managed SDK 启动埋点读取账号时的链，不能直接当作原生令牌认证的服务端拒绝记录；当前文件对应后续会话，不能用它重建首次变空前的因果。

正常成功的原神令牌流程也包含名为 `AccountCheckLogout` 的 SDK 检查步骤，例如 11 月 28 日 `NativeSDK.log:868–887` 和 11 月 30 日 `:1290–1309`。这个函数名本身不是用户退出或令牌删除证据；应与明确的 `account_list_delete_account` 事件区分。

## 11 月 29 日晚至 30 日：一次真实跨夜成功

| 证据 | 已证实内容 |
| --- | --- |
| 原神 `output_log.txt.last`，文件最后写入 11-29 19:21:30 | `:2614` 为 `OnSDKLoginCB`；`:3193` 为 `OnEnterSceneDoneRsp`；`:3250` 为 `EnterSceneDoneFinish`；UID 字段存在，但未读取输出其值 |
| 原神 `NativeSDK.log:1290`，11-30 12:23:53.025 | `into LoginByToken.`；该会话没有密码登录 jobber、账号删除事件或风险错误记录 |
| 原神 `NativeSDK.log:1294–1309`，11-30 12:23:53.303 起 | 正常账号检查链，与 11 月 28 日成功会话一致 |
| 原神 `output_log.txt`，文件最后写入 11-30 12:26:12 | `:2319` 为 `OnSDKLoginCB`；`:2910` 为 `OnEnterSceneDoneRsp`；`:2956` 为 `EnterSceneDoneFinish`；UID 字段存在，未输出其值 |
| 用户实际反馈 | 12:23 直接进入，无需输入密码 |

这证明 29 日晚保存的原神会话在 30 日仍可直接复用。日志未给三游长期稳定性或服务端全部策略提供同等证据。

## 只读复核方法

三游原生 SDK 日志均已验证为 UTF-8，无 BOM。其头部时间格式为 `MMDD/HHMMSS.mmm`，例如 `1129/071108.299`，不是 `YYYY-MM-DD HH:MM:SS`。

以下命令只读取日志，且只输出行号、时间和预先指定的固定事件。它不输出请求、账号、UID、令牌、设备标识或原始错误正文，也不启动游戏。可在已有 Python 环境运行：

```powershell
@'
from pathlib import Path
import json, re

root = Path.home() / 'AppData/LocalLow/miHoYo'
logs = [('genshin', '原神', 'NativeSDK.log'),
        ('starrail', '崩坏：星穹铁道', 'MiHoYoSDK.log'),
        ('zzz', '绝区零', 'NativeSDK.log')]
for game, folder, name in logs:
    path = root / folder / 'logs' / name
    for line, text in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        stamp = re.search(r':(\d{4})/(\d{6}\.\d+):', text)
        events = []
        if 'into LoginByToken.' in text: events.append('token-login-start')
        if 'AccountPlatAccountLoginJobber.cpp' in text: events.append('password-page')
        if 'AccountPlatPhoneLoginJobber.cpp' in text: events.append('phone-page')
        if '"event":"account_list_delete_account"' in text.replace(' ', ''):
            events.append('delete-account-record')
        error = re.search(r'\berror\s+code\s+is:\s*(-?\d+)', text, re.I)
        if error: events.append('server-error:' + error.group(1))
        if events:
            print(json.dumps({'game': game, 'line': line,
                'time': '/'.join(stamp.groups()) if stamp else None,
                'events': events}))
'@ | python -
```

行号是本次读取时的原始文件行号；游戏后续重建或轮转日志后可能改变。复核成功必须同时核对登录回调和进入场景记录，不能只凭是否有报错、凭据长度或单个函数名下结论。
