# 知识库文件解析入库系统：开发说明

> 给编码代理：按第 10 节的里程碑顺序实现，每个里程碑的测试通过后再进入下一个。本文没写的功能不要添加。

## 1. 目标与范围

通用的文档预处理模块：网页上传文件 → 解析为 Markdown → 切片 → 存入 Postgres。

- 支持：`.docx` `.pptx` `.xlsx` `.pdf`
- 不做：旧版 `.doc/.ppt/.xls`、向量检索、多租户、细粒度权限、Agent 接入与管理、业务指标计算
- 通用性：业务字段放 `metadata`，代码中不得写死“课程”“学期”等概念

## 2. 技术栈

| 层 | 选型 |
|---|---|
| 语言 | Python 3.12 |
| Web | FastAPI + Jinja2 + HTMX（不需要 Node 构建） |
| 数据访问 | SQLAlchemy 2 + psycopg 3，迁移用 Alembic |
| 数据库 | `postgres:16`（不使用 pgvector 或其他向量扩展，不建 embedding 字段） |
| 解析 | `markitdown[pdf,docx,pptx,xlsx]`、`markitdown-ocr`、`openai` |
| 任务队列 | Postgres `FOR UPDATE SKIP LOCKED`，独立 worker 进程 |
| 部署 | docker compose：`db`、`web`、`worker` |
| 测试 | pytest，使用真实 Postgres |

依赖版本锁定在 lock 文件中。

## 3. 目录结构

```
app/
  main.py          # FastAPI 入口
  config.py        # 环境变量、projects.yaml 读取与校验
  db.py models.py
  routes/          # pages.py, api.py
  services/        # upload.py, storage.py
  parsing/         # base.py, markitdown_parser.py
  chunking/        # markdown.py, pptx.py, xlsx.py
  worker.py
  templates/
migrations/
tests/fixtures/
projects.yaml
docker-compose.yml  Dockerfile  .env.example
```

## 4. 配置

`.env`（不提交 git，提供 `.env.example`）：

```
DATABASE_URL=postgresql+psycopg://kbadmin:CHANGE_ME@db:5432/agent_kb_v2
STORAGE_DIR=/data/files
MAX_UPLOAD_MB=50
CHUNK_MAX_CHARS=1000
OCR_ENABLED=false
OCR_BASE_URL=https://api.deepseek.com
OCR_API_KEY=
OCR_MODEL=deepseek-flash
WEB_USER=admin
WEB_PASSWORD=CHANGE_ME
```

使用独立的新数据库 `agent_kb_v2`，避免与现有库的同名表冲突。

`projects.yaml` 定义每个项目的元数据字段，上传表单和校验都由它生成：

```yaml
teaching:
  label: 教学资料
  fields:
    - {key: course, label: 课程, required: true}
    - {key: term, label: 学期, required: true}
    - {key: category, label: 资料类别, required: true, options: [讲义, 教案, 案例, 课表]}
```

项目名和字段 key 只允许 `^[a-z][a-z0-9_]*$`。

## 5. 数据库

```sql
CREATE SCHEMA kb;

CREATE TABLE kb.documents (
  id          bigserial PRIMARY KEY,
  project     text NOT NULL,
  file_name   text NOT NULL,
  file_ext    text NOT NULL,
  file_size   bigint NOT NULL,
  file_path   text NOT NULL,
  file_hash   text NOT NULL,              -- SHA-256
  metadata    jsonb NOT NULL DEFAULT '{}',
  status      text NOT NULL DEFAULT 'pending'
              CHECK (status IN ('pending','processing','ready','failed')),
  error       text,
  attempts    int NOT NULL DEFAULT 0,
  locked_at   timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project, file_hash, metadata)
);
CREATE INDEX ON kb.documents (status, created_at);

CREATE TABLE kb.chunks (
  id           bigserial PRIMARY KEY,
  document_id  bigint NOT NULL REFERENCES kb.documents(id) ON DELETE CASCADE,
  seq          int NOT NULL,
  heading_path text NOT NULL DEFAULT '',
  content      text NOT NULL,
  UNIQUE (document_id, seq)
);
```

## 6. 上传与任务流程

上传（web）：

1. 校验扩展名、大小、文件实际类型（OOXML 为包含对应目录的 zip，PDF 以 `%PDF` 开头）和必填元数据。
2. 流式写临时文件并计算 SHA-256。
3. 移到 `STORAGE_DIR/{project}/{uuid}/original.{ext}`。原始文件名只存数据库，不用于拼路径。
4. 插入 `documents`（pending）。命中唯一约束则删除文件，返回 409 和已有文档 ID。

处理（worker）：

1. 用短事务领取任务：`FOR UPDATE SKIP LOCKED`，置为 `processing`，记录 `locked_at`，`attempts + 1`。
2. 事务外解析，结果保存为同目录下的 `parsed.md`。
3. 切片。
4. 一个事务内：删除旧 chunks、写入新 chunks、置为 `ready`。
5. 异常则置为 `failed` 并记录可读的原因。
6. `processing` 超过 30 分钟视为中断：`attempts < 3` 重新排队，否则置为 `failed`。

## 7. 解析

```python
class Parser(Protocol):
    def parse(self, path: Path) -> str: ...   # 返回 Markdown
```

默认实现 `MarkItDownParser`。`OCR_ENABLED=true` 时传入 `enable_plugins=True`、`llm_client`、`llm_model`。

- `markitdown-ocr` 在缺少 `llm_client` 时会静默跳过。启用 OCR 但配置不全时，worker 必须启动失败。
- worker 启动时用一张带固定文字的测试图片自检 OCR，识别不到该文字则启动失败。
- 启用 OCR 会把图片发送给外部模型接口，在上传页显示此提示。
- 解析结果去除空白后少于 20 个字符，标记 `failed`（提示：可能是扫描件，请启用 OCR）。
- 解析超时 15 分钟（放在子进程中执行，便于终止）。

## 8. 切片

输入 Markdown，输出 `[{seq, heading_path, content}]`，`seq` 从 1 开始，不做重叠。

| 类型 | 规则 |
|---|---|
| docx / pdf | 按 `#` 标题层级切；代码块内的 `#` 不算标题 |
| pptx | 按 `<!-- Slide number: N -->` 分页，`heading_path` 为“第N页 > 页标题” |
| xlsx | 按工作表（`## 表名`）切 |

通用规则：

- 超过 `CHUNK_MAX_CHARS` 时依次按空行、换行、句号拆分，最后才硬切。
- 表格按行拆分，每块重复表头；单行超长时保留整行。
- 只有标题没有正文时不生成单独的块，标题保留在子级 `heading_path` 中。
- 找不到任何标题时按段落和长度切，`heading_path` 为空。
- 实现前先用样例文件确认 markitdown 实际输出的页码和表名格式，以实际输出为准。

## 9. Web 页面与接口

所有页面和接口使用 HTTP Basic 认证。写操作校验 `Origin`，防止跨站请求。

| 页面 | 内容 |
|---|---|
| `/upload` | 选项目，按配置生成表单，支持多文件，逐个显示结果 |
| `/documents` | 列表、按项目和状态筛选、分页、状态每 3 秒刷新 |
| `/documents/{id}` | 文件信息、错误原因、切片预览、重试、删除 |

| 接口 | 说明 |
|---|---|
| `POST /api/documents` | multipart 上传，返回 202 |
| `GET /api/documents` | 列表 |
| `GET /api/documents/{id}` | 详情 |
| `GET /api/documents/{id}/chunks` | 切片，分页 |
| `POST /api/documents/{id}/reprocess` | 重新处理；`processing` 中返回 409 |
| `DELETE /api/documents/{id}` | 删除记录和文件；`processing` 中返回 409 |

切片内容按纯文本转义显示，不渲染其中的 HTML。

## 10. 里程碑与验收

1. **基础**：compose、迁移、配置。验收：`docker compose up` 后三个服务正常。
2. **切片**：纯函数与单元测试。验收：覆盖标题层级、超长段落、大表格、代码块、无标题。
3. **解析与 worker**：验收：四种格式样例从 pending 到 ready；损坏文件为 failed；两个 worker 不重复处理。
4. **上传与页面**：验收：重复上传返回 409；缺必填元数据返回 422；删除后文件和切片清除。
5. **OCR**：验收：含图片文字的样例能在 chunks 中查到该文字；配置错误时启动失败。

## 11. 部署要求

- 数据库端口只绑定内网 IP；`db` 的 `mem_limit` 至少 1g。
- 数据库卷和文件目录都要持久化和备份。
- README 写明启动、初始化、备份和恢复步骤。
