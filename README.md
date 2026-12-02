# pim — 支持部分索引的查询匹配器

一个迷你内存查询引擎，核心是一个**部分索引（partial index）感知的查询匹配器**：
索引只收录谓词为 TRUE 的行，匹配器负责决定查询能否使用索引、如何使用，
并在索引覆盖不全时通过补集扫描找回索引中缺失的数据。

## 运行测试

```bash
python3 -m pytest          # 121 个测试
```

## 核心概念

### 三值逻辑的旧版筛选语义（`pim/expr.py`）

过滤遵循经典 SQL 三值逻辑：谓词为 **TRUE** 的行才通过，FALSE 与
UNKNOWN（NULL）都被丢弃（`legacy_filter`）。部分索引的成员资格同样如此：
只有谓词为 TRUE 的行进入索引。因此索引的**补集**不是 `NOT pred`
（UNKNOWN 的否定仍是 UNKNOWN），而是 `pred IS NOT TRUE`（FALSE ∪ UNKNOWN）。
`ComplementScan` 正是按这个语义找回索引之外的行。

### 表达式等价（`canon`）

规范化把语义等价的表达式归一为同一结构，匹配器据此识别等价：

- 交换律操作数排序：`5 = x` → `x = 5`
- 比较方向翻转：`5 < x` → `x > 5`
- NOT 下推（De Morgan、比较取反）、双重否定消除
- 常量折叠（含 NULL → UNKNOWN：`x = NULL` → UNKNOWN）
- AND/OR 扁平化、去重、同一律吸收（`x AND TRUE → x`，三值逻辑下成立）

### 条件蕴含（`pim/match.py` 的 `implies(a, b)`）

证明"凡使 `a` 为 TRUE 的行，`b` 必为 TRUE"。**可靠但不完备**：证不出就返回
False，规划器退到安全计划。规则包括：等价自反、AND 弱化、OR 分解、
区间包含（`x = 5` ⇒ `x > 0`）、`x = c` ⇒ `x IS NOT NULL`、
`x = c1` ⇒ `x <> c2`、矛盾前件（`x = 5 AND x = 7`）蕴含一切。

**参数未知时的退路**：`x = ?` 在 PREPARE 时值未知，蕴含不可证 →
通用计划退为全扫；EXECUTE 绑定参数后重新证明，可能解锁索引计划
（同一条准备语句，参数切换 ⇒ 计划切换）。

### 计划与代价（`pim/planner.py`）

对每个部分索引，按蕴含结果生成候选：

| 蕴含结果 | 候选计划 |
|---|---|
| 可证 | `IndexScan`（可带键约束）——匹配行都在索引里 |
| 不可证 | `Append(IndexScan, ComplementScan)`——索引覆盖一部分，补集找回缺失的行/组 |
| 总是 | `SeqScan` 兜底 |

代价（每检查一行的单位成本）：`SeqScan 1.0`，`IndexScan 1.2`，
`ComplementScan 1.0`（补集经索引元数据直接寻址），`Append` 每行加 0.05，
`Aggregate` 每输入行加 0.2。取代价最低者，平局优先 IndexScan → Append → SeqScan。

聚合查询（GROUP BY）下，Append 计划让**只存在于补集中的组**（例如全部行
x 为 NULL 的组）也能出现在结果里——这是"查找聚合行时仍要得到索引中缺失的组"。

### 准备语句与索引条件变更（`pim/engine.py`）

- `prepare(name, sql)` 构建参数未绑定的通用计划（可能因不可证而退为全扫）
- `execute(name, params)` 每次按绑定值构建定制计划
- `alter_index(name, where)` 修改索引条件 → 重建索引并递增代际号；
  过期的准备语句下次使用时自动重新规划，逐行结果不受影响

## 示例

```
>>> e.explain("SELECT g, COUNT(*) AS c FROM t WHERE g = 'a' GROUP BY g")
Aggregate  (cost=10.20 rows=8)  group by: g  aggs: count(*)
  Append  (cost=8.60 rows=8)
    IndexScan using idx_g on t  (cost=1.20 rows=1)  key: g = 'a'  filter: (g = 'a')
    ComplementScan using idx_g on t  (cost=7.00 rows=7)  keeps rows where (x > 0) IS NOT TRUE  filter: (g = 'a')
```

## 测试对照（tests/）

- `test_tvl.py` — 三值真值表、旧版筛选、补集 == IS NOT TRUE
- `test_canon.py` / `test_imply.py` — 等价与蕴含规则
- `test_plans.py` — EXPLAIN 计划形态与代价比较（索引 vs 全扫）
- `test_aggregates.py` — 缺失组找回、空分组、NULL 组键
- `test_prepare.py` — 参数退路/切换、索引条件变更后的重规划
- `test_e2e_random.py` — 随机数据/索引/查询下，引擎结果与暴力参考逐行一致
