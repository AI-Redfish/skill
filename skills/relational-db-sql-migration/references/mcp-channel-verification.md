# MCP 通道实测回滚（本机无 mysql/ksql CLI 时）

> 内容：经 AgentR MCP 数据源工具（`mysql_*` / `kingbase_*`）完成「SQL 实测回滚闭环」的操作路径、工具行为与零残留核验方法。
> 何时读：SQL 语法实测前发现本机无 `mysql`/`ksql` 客户端，且会话已加载 AgentR 数据源 MCP（`mcp__agentr_db` 或同构的 `mcp__agentr_remote`）时；与 [http-channel-verification.md](http-channel-verification.md) 二选一，MCP 通道优先（凭据不进上下文、连接按名称选取）。
> 适用范围：DML 类迁移的事务回滚验证（MySQL 8.0 / KingbaseES V8R6 实测通过）。DDL 验证仍按 SKILL.md「沙箱库 / 快照恢复」方案。
> 来源：2026-12-03 归档 `6.0.9.2.1.2/.7`（删除菜单）实测：MySQL 147（8.0.46）、Kingbase 127（V008R006C009B0014）。

**工具发现与连接**

1. 在 codemode 内 `searchTools("mysql")` / `searchTools("kingbase")` 列出工具；工具名前缀以会话实际加载的 MCP 服务为准（`mcp__agentr_db__` / `mcp__agentr_remote__`）。
2. `*_list_connections` 按连接名（用户指定，如「147」）取 `connectionId`，不写死、不猜；凭据只在 MCP 配置中，不读取、不回显、不落盘。
3. `*_test` 连通（返回服务端版本，写入汇报）；`SELECT 1` 通过后才进入执行。
4. 非生产确认：只能在与生产隔离的测试库执行；无法确认时先问一句。

**工具行为（实测结论，决定脚本怎么写）**

| 行为 | 结论 | 对策 |
| :-- | :-- | :-- |
| `*_read` 多语句 | 拒绝（仅单条 SELECT/SHOW/DESCRIBE/EXPLAIN） | 只读核验逐条或 UNION ALL 合并 |
| `*_query` 多语句 | 支持，**只返回最后一个结果集** | 核验 SELECT 放最后；多项计数用 `UNION ALL` 合成一个结果 |
| 连接粘滞 | 顺序 `await` 调用复用同一连接（`CONNECTION_ID()` / `pg_backend_pid()` 不变）；`Promise.all` 并行可能取到不同连接 | 事务步骤一律串行；跨调用 `BEGIN … ROLLBACK` 可行 |
| `database` 参数 | 覆盖连接默认库；MySQL 文件内 `USE` 在多语句中同样生效 | Kingbase 各 schema 位于不同 database，每库独立事务，分别 BEGIN/ROLLBACK |
| 文件原样执行 | codemode 内 `tools.bash({command: 'cat "<文件>"'})` 取 `.output` 拼入 SQL | 不手抄、不改写，验证的就是归档文件本身 |

**执行前检查**

1. MySQL：`SELECT engine, COUNT(*) FROM information_schema.tables WHERE table_schema IN (<库>) AND table_name IN (<受影响表>) GROUP BY engine` → 必须全为 InnoDB；存在 MyISAM 时事务不可回滚，改走沙箱库/快照。
2. 基线计数：对受影响表逐表 `COUNT(*) WHERE <主键条件>` 合并为一条 `UNION ALL`，记录执行前数值。
3. 目标库无目标行时（如新环境尚未执行过被撤销脚本）：在同一事务内**造数**以覆盖真实删除/更新路径——优先执行归档中引入该数据的幂等脚本（`INSERT … WHERE NOT EXISTS`），或最小化 `INSERT … SELECT … FROM (…) n JOIN (SELECT * FROM <表> LIMIT 1) s ON 1 = 1` 复制参照行状态；再造数后计数须 > 0。

**标准序列（每个 database 一组，串行执行）**

```text
A: START TRANSACTION;  [造数]  <脚本全文>  <脚本全文>(幂等二跑)  <核验 SELECT>
   → 返回事务内计数（删除类应为 0）
B: ROLLBACK;  <基线 SELECT>
   → 与执行前基线逐项一致
C: 零残留核验（见下）
```

- 任一调用报错（语法错、表不存在）：下一次调用先单独 `ROLLBACK;` 清理，再修 SQL 重跑；不得把残留事务留到下一次验证。
- 幂等证明：同一事务内脚本连跑两遍无报错，且第二遍后计数与第一遍一致。

**零残留核验**

- MySQL：先 `ROLLBACK;`，再 `SELECT … FROM information_schema.innodb_trx WHERE trx_mysql_thread_id = CONNECTION_ID()` 应为空。坑：探针 SELECT 自身执行期间会短暂出现在 `innodb_trx`，不要在同一条语句里边查边判，先 ROLLBACK 再单独查。
- Kingbase：`ROLLBACK; SELECT backend_xid, state FROM pg_stat_activity WHERE pid = pg_backend_pid()` → `backend_xid` 为 NULL。坑：KingbaseES V8R6 的 `pg_stat_activity` 没有 `xact_start` 列，不要照搬 PostgreSQL 查询。
- 序列：显式主键表不受影响；若造数使用了序列主键，按 SKILL.md「序列回滚例外」单独核对并如实报告。

**汇报补充（SKILL.md 四项之外）**

| 项 | 记录内容 |
| :-- | :-- |
| 通道 | MCP 连接名 + 引擎/服务端版本（不含凭据） |
| 造数 | 是否造数、造数脚本（归档版本号）、造数后计数 |
| 事务内核验 | 一跑/二跑后计数 |
| 回滚核验 | 基线对比结果 + `innodb_trx` / `backend_xid` 实证 |

**限制**

- 事务回滚只证明 DML 可撤销；不验证 Flyway 占位符替换与 `outOfOrder` 行为（见 [flyway-version-ordering.md](flyway-version-ordering.md)）。
- 连接粘滞是实测行为而非接口契约：跨调用事务前先用 `CONNECTION_ID()` / `pg_backend_pid()` 连查两次确认一致，再开始 `BEGIN`。
