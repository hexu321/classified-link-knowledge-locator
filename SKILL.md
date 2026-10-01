---
name: classified-link-knowledge-locator
description: 在本地 Markdown 知识库中执行多路检索：DevSpace 精确搜索、SQLite FTS5/BM25、trigram 中文模糊搜索、可插拔语义搜索，以及 LLM 重排；命中后回读原始文件再回答。用于“我以前存过什么”“这里有没有讲过某观点”“帮我从知识库找相关资料”等场景。
---

# Classified Link Knowledge Locator

这个 Skill 的目标不是维护分类，而是让不断增长、主题任意的本地知识库仍然能被快速找回。

默认知识根目录：

`E:\Flix Windows\全新库\A4专题研究\B10个人调整（支援未来！！！）\【学习体系】框架\【学习体系】链接整理：分类`

默认派生索引：

`E:\Flix Windows\_knowledge_search\classified-link-knowledge.sqlite3`

Obsidian Markdown 是唯一事实来源；SQLite 索引只是可删除、可重建的搜索缓存。不要为了检索要求用户维护 category/topic/use_case 等 Metadata。

完整设计见：

`E:\Flix Windows\.windsurf\skills\classified-link-knowledge-locator\DESIGN.md`

## 检索总流程

```text
用户问题
  ↓
理解搜索意图并生成少量查询扩展
  ↓
A. DevSpace filename / grep / glob 精确搜索
B. SQLite FTS5 / BM25 全文检索
C. SQLite FTS5 trigram 中文模糊检索
D. 语义向量检索（后端可用时）
  ↓
RRF 合并、去重
  ↓
取约 20～40 个候选
  ↓
由当前 LLM 根据“用户真正想找什么”重排
  ↓
回读 Top 5～10 对应原始文件/相关区块
  ↓
基于原文回答
```

## 强制原则

1. **不依赖分类 Metadata**
   - 不要求新增或维护 domain、topic、knowledge_type、use_case 等字段。
   - 文件夹、文件名、已有标题和已有正文只是自然内容，不是检索前置条件。

2. **原文件是真相**
   - 搜索数据库只负责找候选。
   - 最终回答前必须回到真实 Markdown/Canvas/图片来源。
   - 遇到 `[[...]]`、`![[...]]`、`.canvas` 时，先遵守 `obsidian-markdown` / `canvas-reader` Skill 的定位规则。

3. **不同检索器各司其职**
   - 专有名词、文件名、数字、公式、代码标识符：优先 DevSpace grep/glob。
   - 已知若干关键词：FTS5/BM25。
   - 中文短语、部分字符串、ASR 错字附近内容：trigram。
   - 只记得意思、不记得原词：语义向量检索。
   - 候选“看起来都像”：LLM rerank。

4. **不能把不同搜索器的原始分数直接相加**
   - 先在 chunk 层使用名次融合（RRF）。
   - 再把同一文档最强的 1～3 个 chunk 按递减权重聚合成文档分数，避免“一篇文档只看第一个命中片段”。
   - 脚本输出每一路 rank、最终 `rrf_score` 与 `support_chunks`，方便 LLM 判断。

5. **语义搜索不可假装成功**
   - 当前本机如果没有可用 embedding 后端，就明确标记 semantic unavailable。
   - 这时使用：查询扩展 + exact + BM25 + trigram + LLM rerank。
   - 不得用 TF-IDF 等词法方法冒充“语义向量”。

## 查询步骤

### 1. 判断是否需要精确搜索

如果用户给出明显的：
- 文件名或标题片段；
- `880`、`A4`、`BGE-M3` 等专有词；
- 代码符号、公式名、插件名；
- 明确字符串；

先用 DevSpace `grep/glob`。命中已经足够明确时，不必为了“走完整流程”强行跑向量检索。

### 2. 先理解用户真正想找什么，再生成查询扩展

搜索前先完成语义理解：判断用户是在找某一篇旧资料、某个观点、某种方法、某个知识点，还是希望综合知识库回答问题。不要把用户原话机械拆词后立刻搜索。

在理解到位后，只生成 2～6 个高价值变体，覆盖：
- 同义表达；
- 常见简称 / 全称；
- 用户描述中的核心概念；
- 可能的口语与书面语差异；
- ASR 常见近似词（有必要时）。

不要生成几十个宽泛关键词造成噪声。

### 3. 更新派生索引

运行：

```bash
C:/Users/19834/AppData/Local/Programs/Python/Python312/python.exe \
  "E:/Flix Windows/.windsurf/skills/classified-link-knowledge-locator/scripts/index_knowledge.py"
```

索引器：
- 递归扫描 `.md`；
- 按文件 `mtime_ns + size + sha256` 判断是否变化；
- 只重建新增/变化文件；
- 自动清理已删除文件的索引；
- 不修改任何知识笔记。

### 4. 运行本地候选检索

```bash
C:/Users/19834/AppData/Local/Programs/Python/Python312/python.exe \
  "E:/Flix Windows/.windsurf/skills/classified-link-knowledge-locator/scripts/search_knowledge.py" \
  --query "用户原问题中的核心检索表达" \
  --expand "查询扩展1" \
  --expand "查询扩展2" \
  --top 30
```

脚本输出 JSON，至少包含：
- `path`
- `filename`
- `heading`
- `snippet`
- `channels`
- `rrf_score`

### 5. LLM rerank

对 Top 20～40 候选，不要机械按 RRF 分数直接回答。

根据用户原问题重新判断：
- 是否真正讨论同一问题；
- 是标题碰巧相似，还是内容真的相关；
- 是原始证据、方法、观点，还是无关提及；
- 用户找的是“某一篇”，还是“所有相关知识”。

留下约 5～10 个最相关候选。

### 6. 回读原文件

对重排后的候选：
- 用 DevSpace `read` 读取真实文件相关区块；
- 长文优先读候选 chunk 附近，再按需要扩展；
- 如果命中 `### ==总结==`，可先读总结快速判断；
- 总结不足时继续读 `### ==应用==` 原文；
- 最终事实以原文件为准，不以 SQLite snippet 为准。

## Chunk 规则

索引不做知识分类，只利用原文本身。

默认：
- 去除 YAML frontmatter；
- 保留 Markdown 标题作为 chunk 上下文；
- 约 800～1200 中文字符形成一块；
- 长段落再切分；
- 相邻 chunk 保留少量重叠；
- 每个 chunk 自动关联 `path / filename / heading`。

这些字段属于搜索引擎定位信息，不属于需要人工维护的知识 Metadata。

## 语义向量层

语义层是可插拔能力，不与 SQLite/Obsidian 耦合。

目标接口：

```text
query
  ↓
embedding backend
  ↓
Top-N chunk_id + similarity
  ↓
与 exact / BM25 / trigram 一起进入 RRF
```

语义后端当前不接入，也不建立 benchmark 题库。未来如果确实需要语义搜索，再根据当时的实际需求单独设计；当前检索质量主要依赖对用户问题的准确理解、动态查询扩展、多路词法召回与 LLM 重排。

## 输出规则

如果用户只是问“我这里有没有相关知识”：
- 是否找到；
- 最相关的 3～8 篇；
- 每篇为什么相关；
- 必要时给出最关键内容。

如果用户问“结合我知识库回答这个问题”：
- 先检索；
- rerank；
- 回读原文；
- 综合多篇内容回答；
- 区分“知识库中明确写了什么”和“模型补充的推理”。

默认只读，不修改任何知识笔记。只有用户明确要求修改/整理时才编辑。
