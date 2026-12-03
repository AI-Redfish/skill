# 菜单删除归档清单（mgr 模板 + ops 租户，双引擎）

> 内容：删除一个菜单（menu_id）时的涉及表清单、执行前只读核对、脚本头注释要点，以及追溯 menu_id 归档历史的方法。
> 何时读：用户要求「删除菜单 XXX」「菜单不要了，补增量 SQL」「这个菜单什么时候加的」时。
> 适用范围：basic-platform-service-sql 的 `basic_platform_mgr`（租户菜单模板）与 `basic_platform_ops`（各租户已下发菜单）；MySQL 与 Kingbase 双端。
> 来源：2026-12-03 归档 `6.0.9.2.1.2`（mgr）/ `6.0.9.2.1.7`（ops），实测 MySQL 147 / Kingbase 127。

**数据分布（决定必须 4 个文件）**

- mgr `sys_tenant_menu`：模板行，`default_distributed=1` 会随下发进入各租户。
- ops `sys_menu`：每个租户一行（147 实测 109 行），另有租户管理员授予的 `sys_role_menu`。
- 删除只做 mgr 不做 ops → 存量租户菜单残留；只做 ops 不做 mgr → 新租户再次拿到。双端文件名逐字相同，内容按引擎转换。

**表清单（先关联后本体；均为无外键的物理删除，顺序不能颠倒）**

| 库 | 关联表（`WHERE menu_id = '<id>'`） | 本体 |
| :-- | :-- | :-- |
| mgr | `sys_tenant_role_menu`、`sys_tenant_menu_rel`、`sys_tenant_menu_mobile_relation`、`sys_tenant_menu_client_relation`、`sys_tenant_menu_tag_rel`、`sys_tenant_template_menu`、`sys_tenant_data_perm_menu`、`sys_tenant_preset_menu`、`sys_entry_api_rel`（`entry_type = 'pc' AND entry_id = '<id>'`） | `sys_tenant_menu` |
| ops | `sys_role_menu`、`sys_data_perm_menu`、`sys_menu_client_relation`、`sys_menu_mobile_relation`、`sys_preset_menu`、`sys_app_menu`、`message_router_menu_rel`、`zz_work_bench` | `sys_menu` |

- 清单来源：归档 `6.0.6.3.36`（应用导出的删除集合）∪ `6.0.9.2.19`（手写惯例）。未纳入 `zz_menu_tag_rel`、`zz_report_push_config`（业务表、无删除先例）；核对时若这两张表有数据，先报告用户再决定。
- 排除备份表（`sys_tenant_menu_2026xxxx`、`*_copy*`、`*_backup_*`）与临时表（`tmp_*`）。

**执行前只读核对（在目标库上）**

1. 表存在性：`SELECT table_name FROM information_schema.columns WHERE table_schema = '<db>' AND column_name = 'menu_id'` → 清单内每张表都应出现（不同环境表集合不同，缺表即从脚本中去掉该行并记录）。
2. 子节点：mgr `sys_tenant_menu` / ops `sys_menu` 中 `parent_id = '<id>'` 计数必须为 0；有子节点先停下报告，不级联删除。
3. 逐表基线计数（一条 `UNION ALL`），记录将被删除的行数；实测后对比。
4. 替代关系：确认同节点 / 同路由是否已有保留菜单（如同节点同 `form_router_name` 的重复菜单），写进脚本头注释作为删除理由。
5. 实测：走 SKILL.md「SQL 实测回滚闭环」；无本地客户端时用 [mcp-channel-verification.md](mcp-channel-verification.md)，目标库无该行时先造数。
6. 版本段：撤销类脚本按 [flyway-version-ordering.md](flyway-version-ordering.md) 核对顺序后再定序号。

**脚本要点**

- MySQL：`USE \`<db>\`;` + 反引号；Kingbase：`SET search_path TO <db>;` + schema 限定表名、无反引号；ID 字面量单引号。
- 头注释必含：背景（菜单名 / ID / 路由 / 父节点 / 由哪个版本脚本引入）、改动（涉及表）、配套脚本（另一库同批版本号）、幂等说明、生效条件（重新登录刷新菜单缓存；模板变更需重新下发租户菜单）。
- 幂等：固定主键 `DELETE`，可重复执行；不写事务控制语句（与 `6.0.9.2.19` 等手写惯例一致，Flyway 默认自行管理迁移事务）。

**追溯 menu_id 归档历史（「这个菜单什么时候加的」）**

```bash
rg -n --no-heading -e "<menu_id>" mysql/<db> kingbase/<db>                      # 现存引用（含关联表、同步流水）
git log --all --format='%h|%ad|%an|%s' --date=iso -S"<menu_id>" -- mysql/<db> kingbase/<db>   # 引入/修改/删除该 ID 的提交
git log --all --format='%h|%ad|%an|%s' --date=iso -- <文件名>                     # 合并重编号后的改名链
git branch -a --contains <commit>                                                # 该提交已进入哪些分支
```

- 同一 ID 会命中初始化脚本（`REPLACE INTO` / `ON CONFLICT`）、增量脚本、同步流水表（`zz_data_sync_producer_trans`）等多处，按文件版本段排序即得时间线；文件名日期段不等于提交时间，以 git 提交时间为准。
- 回答时按「版本段 → 提交时间 → 作者 → 说明」列表，并指出当前最终状态（仍存在 / 已删除 / 改名）。
