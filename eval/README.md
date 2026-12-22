# 评估

对「分类」与「截止时间抽取」两项能力做量化评估。

## 为什么这个目录重要

其他模块证明的是"我做出来了"，这里证明的是"我做对了多少"。
两者在答辩时的分量完全不同 —— 前者是陈述，后者是可追问、可复现的证据。

## 快速开始

```bash
# 1) 生成待标注的候选（离线样本，不需要登录）
python eval/label_tool.py export --from fixture

# 2) 逐条标注
python eval/label_tool.py review

# 3) 校验（挡住体系外的类别、重复 id、格式错误）
python eval/label_tool.py validate

# 4) 出报告
python eval/evaluate.py
```

产物：

| 文件 | 说明 |
|---|---|
| `labels/gold_v1.jsonl` | 标注集（标准答案）。**一行一条，可直接 diff** |
| `labels/deadline_gold.jsonl` | 截止时间标注（需正文样本） |
| `reports/classification_rule_engine.md` | 报告正文 |
| `reports/classification_rule_engine.json` | 明细，便于进一步分析 |
| `reports/confusion_rule_engine.png` | 混淆矩阵图 |

> ⚠️ `reports/` 下的文件都是**生成的**，文件头也写明了「请勿手工编辑」。
> 改标注集或改代码后重跑一次，每个数字都会重新计算。
> 手写报告的问题在于：改了代码，报告里的数字不会跟着变。

## 三个子命令的分工

```
label_tool.py export    →  建候选（可从离线样本或数据库取）
label_tool.py review    →  标（交互式，带防手抖保护）
label_tool.py validate  →  挡（脏数据不许进评估）
evaluate.py             →  算 + 出报告
```

拆成四步而不是一步跑完，是因为**标注要花人的时间**。
分开之后，标注可以分几次做、中途校验、出了问题只重跑受影响的那一步。

## 从 20 条扩到 100 条

当前标注集是 20 条真实通知（离线样本，2026-10-01 抓取）。
要扩到有统计意义的规模，需要先有更多真实数据：

```bash
# 1) 跑一次真实同步（需要登录，抓取正文也需要时间）
python run_backend.py            # 启动后点「立即同步」，或
curl -X POST http://127.0.0.1:8000/api/sync/all

# 2) 从数据库导出候选（默认取 1000 条）
python eval/label_tool.py export --from db --out eval/labels/gold_v2.jsonl

# 3) 随机抽 100 条标注（同一种子可复现）
python eval/label_tool.py export --from db --sample 100 --seed 20261006 \
    --out eval/labels/gold_v2.jsonl

# 4) 标注 + 校验 + 出报告
python eval/label_tool.py review eval/labels/gold_v2.jsonl
python eval/label_tool.py validate eval/labels/gold_v2.jsonl
python eval/evaluate.py --gold eval/labels/gold_v2.jsonl
```

> `--seed` 不是摆设：评估结果要能复现，抽样就不能每次不一样。

## 评估大模型

有两种方式，用途不同。

### A. 读数据库里已有的结果（不联网）

先让程序跑一轮分析，再读结果：

```bash
# 1) 在界面「设置」里填好 Base URL / API Key / 模型名
# 2) 触发一次分析
curl -X POST http://127.0.0.1:8000/api/ai/analyze/pending

# 3) 读数据库里的结果来评估
python eval/evaluate.py --system db --out eval/reports/classification_llm.md
```

### B. 提示词版本对比（会联网）

`--system llm_v1` / `llm_v2` 直接用指定提示词版本对标注集逐条调用大模型。
**这是唯一会联网的预测器**，需要可用的 API Key。

```bash
python eval/evaluate.py --system llm_v1 --no-chart
python eval/evaluate.py --system llm_v2 --no-chart
python eval/compare_prompts.py        # 汇总成一张对比表
```

产物：`reports/prompt_comparison.md`。

> ⚠️ **踩过的坑**：`classify_v2.md` 曾经整篇没有 `{title}` 等占位符，
> 模型拿到的永远是空模板，于是对比跑出 15% —— 看起来像"v2 很差"，
> 实际是"v2 压根没喂进数据"。现在 `tests/test_ai.py`
> 有测试钉死"每个提示词版本都必须含全部占位符"。

于是就有了「规则引擎 vs 大模型 vs 不同提示词版本」的横向对比 ——
这是答辩时最值得展示的一张表。注意 v1/v2 对比要求**同模型、同输入、
只换提示词**，否则差异里混进了别的变量。

## 几个容易忽略的方法学问题

### 1. 不要拿评估集调参

报告最后一节专门写了这件事。发现 `行政 → 奖学金` 错了，
去改关键词表，然后拿同一批数据报"准确率提升到 95%"——
这个数字没有意义，那是在评估集上做的拟合。

正确做法：**冻结当前结果作为基线，改完之后换一批新样本重测**。
本项目抓取成本高（三条设计红线），所以这条比"划分训练/测试集"更可行。

### 2. 标注时不要看系统预测

`review` 默认**不显示**系统预测。这是方法学要求，不是省事：

> 先看到系统答案再打标签 = 锚定效应
> 标出来的"标准答案"会系统性地偏向系统，准确率被高估

复核场景（已有初标，只是核对）可以用 `--hint` 显式打开。

### 3. 未定义 ≠ 0

某个类别一次都没被预测过时，它的精确率是 `0/0`，**没有定义**，不是 0。
两者含义完全不同（"预测了但全错" vs "根本没预测过"）。

如果都记成 0，宏平均会被无端拉低，而报告里看不出原因。
所以 `metrics.py` 用 `None` 表示未定义，报告里显示为 `—`，
并在正文里**显式列出"有样本却从未被预测"的类别** ——
不这样做的活，平均分会被"美化"，读者却以为一切正常。

### 4. 小样本必须报置信区间

n=20、全对时，常见的 Wald 区间会给出 `[100%, 100%]`，荒唐。
Wilson 区间给 `[83.9%, 100%]`，这才是诚实的说法。
`metrics.py` 用的是后者，报告里准确率永远和区间一起出现。

### 5. 标注集本身也要被审查

报告第 5 节列出**标注存疑的条目**（换个标注者可能给出不同答案的）。
不把它们剔除（那等于挑对自己有利的数据），但必须让读者知道它们存在。

## 模块说明

| 文件 | 职责 | 依赖 |
|---|---|---|
| `metrics.py` | 指标计算与渲染 | **无**（纯函数，不碰文件/数据库/项目模块） |
| `label_tool.py` | 标注流程 | 只在 `--from db` 与 `--hint` 时才 import 项目模块 |
| `evaluate.py` | 跑评估、出报告 | 依赖 `metrics.py` + 被测系统 |

`metrics.py` 刻意做成零依赖：混淆矩阵算错了，整份报告的结论就全错了，
而这是最难靠肉眼发现的那类错误。零依赖才方便用构造出来的小样本反复验证
（见 `tests/test_eval_metrics.py`，46 个测试全部手算期望值）。

## 测试

```bash
python -m pytest tests/test_eval_metrics.py tests/test_eval_label_tool.py -q
```

72 个测试，约 0.5 秒。
