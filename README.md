# 手工展台补位预测

微桥手作周市的展商候补岗的纯后端工作流。候补名额按展商确认间隔和此前摆摊记录调整。全量电话确认容易占满开市前的排班，靠固定天数会漏掉尚未确认且需搬运的摊位。把候补叫号概率、保留时段与需要人工核实的展台交接给排位岗。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18279/healthz
curl --fail http://127.0.0.1:18279/api/workflow
```

直接访问 API 使用端口 19279，通过网关使用 18279，PostgreSQL 映射至 17779。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `craft-standby-s14.csv` 的合成观测、一个演示用市日 `craft-market-s14-day1`（该日合成排班在九成门槛之上）及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-craft-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/maker-booth-history` 定位 `craft-standby-s14.csv`。自有批次通过 `POST /api/maker-booth-history` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 Probit 二元分类 指标 `holdout_auc`。门槛为 ≥ 0.81，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18279/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-craft-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/stand-backfill-roster` 发布手工展台补位预测的交接结果，主字段为 `standby_probability`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。
按 `queue` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。各组同时汇总 `hold_unload_minutes`。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 开市前排班

补位预测给出单摊概率后，排班岗用它安排卸货帮工。一个"市日"（`market-days`）由区、摊、帮工班次和往届同场记录描述一次，之后只登记事件：
摊确认是否需要补位（`confirmation`），或帮工班实际开工（`shift_start`）。两者按登记先后统一编号处理。

### 概率与重估

- 各摊补位概率由往届同场记录和已确认摊位共同拟合（Probit），对全部未确认摊位一次性重算。每次确认都会触发重估，所以确认一个摊会改变其余待定摊的概率（`POST /api/market-days/{id}/events` 返回最新的 `pending_stalls`）。
- 已确认的摊按确认结果记为确定值（`needs_standby=1` 概率为 1，`0` 为 0），不再参与抽样。

### 排区与够人概率

- 把每个摊建模为"需要/不需要帮工"的一次伯努利事件。某区在某个时刻"够人"当且仅当此刻需要帮工的摊位数不超过该区在班的帮工数。
- 各区相互独立，整场"全程够人"的概率为各区概率之积。摊数不超过 14 的区用精确枚举求得概率；更大的区用固定种子、跨方案共享随机数的蒙特卡洛（`sample_draws`、`sample_seed` 可调），同一套随机数让方案之间的比较可复现。
- **已开工的班守原区**；**未开工的班只调区**。目标是在此约束下让整场够人概率最高。不会改变任何班次的起止时间，因此**总工时不变**（响应 `total_work_minutes`）。
- 最优排法的概率低于九成（`0.9`）时，**保留原排班**（`retained_original=true`）并在 `gap` 中给出各区缺口：预计缺口分钟、出现在何时、缺人概率。达到九成才采用新排法。

### 并发与重试

- 事件按登记顺序应用；后到的确认与开工按登记先后落库，登记时对市日行加锁，序号在锁内分配。
- 登记时携带 `Idempotency-Key` 头。同一份确认重试会直接返回当前排班（`applied=false`），不会重复调班或重复计数。

### 回读

- `GET /api/market-days/{id}` 返回在用排班：`zone_assignment`（每班原区/现区/是否已开工/是否调区）、`staffing_probability`（整场够人概率）、`zone_probabilities`、`gap`、`total_work_minutes`，以及 `pending_stalls`（含各自补位概率）、`confirmed_stalls` 与事件流 `events`。
- `GET /api/market-days` 分页列出各市日的摘要（含当前够人概率与是否保留原排班）。

### 请求样例

```bash
# 1) 建立市日（开市前排班）
curl --fail http://127.0.0.1:18279/api/market-days \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"s14-day1","zones":["east","west"],"history":[...],"stalls":[...],"shifts":[...]}'

# 2) 登记摊确认（可重试，幂等）
curl --fail http://127.0.0.1:18279/api/market-days/$DAY/events \
  -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: stand-01-confirm' \
  -H 'Content-Type: application/json' \
  -d '{"kind":"confirmation","stall_id":"stand-01","needs_standby":1}'

# 3) 登记某班开工（此后该班守原区）
curl --fail http://127.0.0.1:18279/api/market-days/$DAY/events \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"kind":"shift_start","shift_id":"crew-e01"}'

# 4) 回读在用排班与够人概率
curl --fail http://127.0.0.1:18279/api/market-days/$DAY -H "Authorization: Bearer $TOKEN"
```

`POST /api/market-days` 与 `POST /api/market-days/{id}/events` 需要 `analyst`；其余读写对所有已登录角色开放。同一名称以相同内容重复建立返回同一市日，内容不同则返回 `409`。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `confirmation_age_days` | 0–45 |
| `past_occupancy` | 0–1 |
| `unload_minutes` | 0–150 |
| `needs_standby` | 0–1 |
| `observed` | 0–1 |

调优字段为 `notify_probability`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本；`standby.py` 拟合补位概率，`scheduling.py` 求解排区，`market.py` 按事件顺序投影市日。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。
- `backend/tests/` 覆盖补位概率、排区、事件顺序与幂等、服务与 HTTP 契约。连接数据库的用例在无 PostgreSQL 时自动跳过。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
