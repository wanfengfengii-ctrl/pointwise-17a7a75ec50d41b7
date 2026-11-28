# 青禾社区辩论赛赛务服务

主持人登记席位和常规发言时限。计时员记录现场的话筒开停，裁判按实际实讲处理程序中断，双方领队在收场后凭常规实录、裁定和补时实录核对固定摘录。

## 运行

需要 Python 3.11 和标准库。运行命令以项目根目录为当前目录。

```sh
python3 -B check_project.py
python3 -B run.py demo
```

回归入口由运行环境提供，发现 `tests` 下的完整 `unittest` 套件。演示使用 `sample.json` 通过环回 HTTP 提交当天记录，使用独立临时库，收场后在相同库路径重开验证复领。日常使用时分别启动两台服务，例如在两个终端运行以下命令。

```sh
python3 -B run.py timer --db timer.sqlite --port 8271 --peer-port 8272
python3 -B run.py ruling --db ruling.sqlite --port 8272 --peer-port 8271
```

两台服务分别初始化各自 SQLite 库。相同库路径可直接重开。演示样例由调用方显式提交。

## 公开接口

POST 接收 JSON 对象，GET 使用同名查询参数。编号是非空字符串，各场次有独立席位和发言顺序，认定、撤单、补时申请按段内编号识别，收场请求按场次内编号识别。各段的 `round_id` 从开场响应取得，各次 `receipt_id` 从对应实录取得。

| 台 | 方法和路径 | 参数 | 结果 |
| --- | --- | --- | --- |
| 计时 | POST `/open` | `meeting_id`，`seats` 为有序的 `{"seat_id":"A","regular_seconds":8}` 对象数组 | `rounds` 和 `current_round` |
| 计时 | POST `/floor_event` | `round_id`、`second`、`action` 为 `on`、`off` 或 `end` | 当前 `floor`，结束时另有 `actual` 和 `next_round` |
| 裁判 | POST `/ruling` | `round_id`、`receipt_id`、`claim_id`、`start`、`end` | 正式认定和该次生效的 `refund_seconds`，或 `pending` |
| 裁判 | GET `/ruling` | `round_id` | 正式认定状态、最近已查实退时和待查项 |
| 裁判 | POST `/withdraw` | `round_id`、`claim_id`、`request_id` | 撤单结局及该次生效时的额度核账，或 `pending` |
| 裁判 | GET `/withdraw` | `round_id`、`request_id` | 原撤单办理状态或已确定的结局 |
| 裁判 | POST `/ruling_correction` | `request_id`、`from_round`、`from_claim`、`to_round`、`to_receipt`、`to_claim`、`start`、`end` | 两席勘正结局（`from`、`to` 各含正式退时与已用秒数），或 `pending` |
| 裁判 | GET `/ruling_correction` | `request_id` | 原勘正待办或已确定的终局 |
| 计时 | POST `/extra` | `round_id`、`request_id`、`action` 为 `prepare`、`start` 或 `advance`。前两种带 `seconds`，推进走时带 `second` | 原申请、`used_seconds`、`available_seconds`，实开后有 `receipt` 和 `progress` |
| 计时 | GET `/extra_lookup` | `round_id`、`request_id` | 当前申请状态、最新余额、已有的首次开讲实录和走时 |
| 计时 | POST `/close` | `meeting_id`、`request_id` | `published` 及固定摘录，或 `pending` 及待结段 |
| 计时 | GET `/review_lookup` | `meeting_id`、`excerpt_id` | 该场次内的原摘录 |

例如，向计时台提交双席开场请求。

```sh
curl -sS http://127.0.0.1:8271/open -H 'Content-Type: application/json' -d '{"meeting_id":"weekend","seats":[{"seat_id":"A","regular_seconds":8},{"seat_id":"B","regular_seconds":6}]}'
```

秒数为整数，JSON 布尔值不作秒数。常规事件从该段零秒起单调推进，同刻按受理顺序处理；同状态事件也更新最近时点。区间左闭右开，零长度开麦和停麦时间不计实讲。常规剩余时长以实际累计开麦计算并截到零，迟到的合法结束保留实际录得的区间。认定区间的起点非负，终点大于起点。裁判先与冻结实讲取交，再计所有有效认定覆盖的并集。空交集退零秒。常规时点、补时长度和补时时点支持 SQLite 有符号整数范围内的非负秒值。

`prepare` 登记正整数时长，随后的 `start` 使用同号同秒数。余额不足以 `rejected` 结案，需另号发起新申请。开讲时全段批准秒数立即计入已用额，走时由该段计时台本地时钟推进，首次开讲实录保持固定。`advance` 使用该段补时时钟的绝对秒数，该时钟初始为零，推进时结算本段所有已开的补时。回包失答可同号同参重试，查询也可读取已提交的原实录。撤单正式结果附有该次生效时的已用及可用秒数，`extra_lookup` 给出查询时的余额。

认定及撤单失答后，以原号重试 POST 可查结；查询会给出目前已确认的状态。新变更与本段已有待查变更相交时可返回 `ruling_busy`，结清已有变更后可重试。裁判台与计时台分别提交，原认定区间留在裁判库。计时侧依据适用的正式退时量实际启动。先实际开讲的补时保留其整段耗用及原实录，裁判台失联期间也可继续走时。

输入类型、区间或字段无效返回 HTTP 400；未知对象或错场查询返回 404；重复登记、错误归属、倒退时点、同号异参等状态冲突返回 409。业务等待或启动额度不足通过 JSON 状态返回。收场待结时不产生成功摘录，普通预领不占用额度，也不单独阻挡收场。签存后可按原收场请求复领，即使裁判台未在线。先前摘录按原样返回。

## 一天剧本

1. 主持人以 A 八秒、B 六秒开场，首段为 A。
2. A 在 0 秒开麦、3 秒停麦、4 秒再开麦、8 秒结束，获得 `[0,3)`、`[4,8)` 的七秒实录。B 接续自己的常规段并固定原录。
3. 裁判依据 A 的实录认定 `[2,5)`，第 2、4 秒各退一秒。B 的实录用于 A 时会被拒绝。
4. 计时员预领两秒，核对已用仍为零。
5. 计时员原号启动两秒，核对固定开讲实录及整段耗用。
6. 主持人在补时未结束时试收场，待办指出仍在开讲的段。
7. 计时员推进本地时钟，主持人收场，固定按 A、B 顺序排列的逐段摘录。
8. 重开后，计时员和领队按原号领取首次开讲实录及摘录。

`session` 管场次与席位，`floor` 录现场话筒与常规实录，`ruling` 处理证据、认定与撤销，`extension` 实际办理补时，`review` 核对、签存并读取摘录。
