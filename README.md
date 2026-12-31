# 知识库文件解析入库系统

一个通用的文档预处理服务：网页上传 `.docx`、`.pptx`、`.xlsx`、`.pdf`，由独立 worker 解析为 Markdown、切片并存入 PostgreSQL。它不包含向量检索、RAG、Agent 或多租户功能。

## 已实现的能力

- 上传时校验扩展名、实际文件结构、大小、项目及动态元数据；SHA-256 检测重复，重复返回 `409` 和已有文档 ID。
- MarkItDown 解析四种格式；解析在独立子进程中运行，默认 15 分钟超时。
- 按标题层级、幻灯片页码和标题、工作表名称切片；表格重分块时重复表头；支持无标题、超长段落、代码块和硬切。
- PostgreSQL `FOR UPDATE SKIP LOCKED` 任务队列；多个 worker 不会同时领取同一任务；`attempts` 同时充当 fencing token，过期 worker 不能覆盖新结果。
- 状态：`pending → processing → ready/failed`。30 分钟未完成的 `processing` 任务自动回收，累计尝试少于 3 次重新排队，否则失败。
- OCR 默认启用；启动前校验配置并用固定测试图片调用视觉模型自检。配置不完整或识别失败时 worker 以退出码 2 启动失败。
- Web 页面：`/upload`、`/documents`、`/documents/{id}`；全部页面和接口使用 HTTP Basic 认证，写操作校验 `Origin`，切片内容自动转义为纯文本。

## 配置

当前真实的 `.env` 已按交付要求写入默认值，不会提交到版本控制；可提交的模板见 [`.env.example`](.env.example)。

| 变量 | 说明 |
|---|---|
| `DATABASE_URL` | SQLAlchemy psycopg 3 URL；当前指向提供的 `192.168.56.78:5432/file_agent` |
| `STORAGE_DIR` | 原件、`parsed.md` 存储根目录；Compose 中使用卷 `/data/files` |
| `MAX_UPLOAD_MB` / `CHUNK_MAX_CHARS` | 单文件上限与切片字符上限 |
| `OCR_ENABLED` / `OCR_BASE_URL` / `OCR_API_KEY` / `OCR_MODEL` | OCR 开关、OpenAI 兼容接口、密钥、视觉模型 |
| `WEB_USER` / `WEB_PASSWORD` | Web 登录凭据；首次使用前请修改示例密码 |

当前 `.env` 中 `OCR_ENABLED=true`，`OCR_API_KEY` 留空。因此 **Web 可以立即启动，但 worker 会按规格拒绝启动**。把有效密钥填入 `OCR_API_KEY` 后启动或重启 worker 即可。

启用 OCR 时，文档内的图片会被发送到 `OCR_BASE_URL` 指向的外部模型服务；上传页会明确提示这一点。

## 启动

### Docker Compose（推荐）

```powershell
# 仅先使用 Web：worker 缺少 OCR 密钥时不会启动
docker compose up --build -d db web

# 补充 OCR_API_KEY 后启动完整三服务
docker compose up --build -d
docker compose ps
```

打开 `http://127.0.0.1:8000`，使用 `.env` 里的 `WEB_USER`、`WEB_PASSWORD` 登录。

Compose 会启动规格要求的 `db`、`web`、`worker` 三个服务。`db` 是 `postgres:16` 备用实例，只绑定 `DB_BIND_IP:DB_HOST_PORT`（默认 `127.0.0.1:55432`），带 1 GB 内存限制和持久化卷。应用默认连接 `.env` 中提供的现有数据库；如需改用 Compose 内置数据库，把 `DATABASE_URL` 改为：

```text
postgresql+psycopg://kbadmin:<POSTGRES_PASSWORD>@db:5432/agent_kb_v2
```

无论连接哪个数据库，只使用其中的 `kb` schema（表：`kb.documents`、`kb.chunks`、`kb.alembic_version`），迁移不会占用或修改其他项目的 `public` 表。

### 本机进程

要求 Python 3.12，已安装的依赖版本全部记录在 [`requirements.lock`](requirements.lock)。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m app.migrate
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

另开终端启动 worker（需先填写 OCR 密钥）：

```powershell
.\.venv\Scripts\python.exe -m app.worker
```

迁移带 PostgreSQL advisory lock；web 与 worker 同时启动也不会并发执行同一迁移。迁移只新增 `kb` schema，不删除或重建整个数据库。

## 页面与接口

- `GET /upload`、`POST /upload`：动态项目表单、多文件上传和逐文件结果。
- `GET /documents`：按项目、状态筛选及分页；状态每 3 秒自动刷新。
- `GET /documents/{id}`：文件信息、错误原因、切片预览、重新处理、删除。
- `POST /api/documents`：multipart，字段 `project`、`files` 及项目元数据；成功返回 `202`。
- `GET /api/documents`、`GET /api/documents/{id}`、`GET /api/documents/{id}/chunks`。
- `POST /api/documents/{id}/reprocess`：`processing` 返回 `409`，其他状态回到 `pending`。
- `DELETE /api/documents/{id}`：`processing` 返回 `409`；删除记录、级联切片并清理文件目录。

所有写操作必须带与当前访问地址同源的 `Origin` 请求头。HTTP Basic 在纯 HTTP 下会明文传输，跨主机部署时请在前面终止 TLS。

## 备份与恢复

数据库和文件目录必须成对备份，且建议先停止 `web`、`worker` 获得一致快照。

### 备份

1. 备份数据库。使用默认外部数据库时，在能访问它的机器执行（不要把真实密码提交到脚本）：

   ```powershell
   New-Item -ItemType Directory -Force backups
   $env:PGPASSWORD = '<数据库密码>'
   docker run --rm -v "${PWD}/backups:/backup" -e PGPASSWORD postgres:16 `
     pg_dump -h 192.168.56.78 -p 5432 -U root -d file_agent -Fc -f /backup/file_agent.dump
   ```

   若使用 Compose 内置数据库：

   ```powershell
   docker compose exec -T db pg_dump -U kbadmin -d agent_kb_v2 -Fc > backups\agent_kb_v2.dump
   ```

2. 备份文件卷：

   ```powershell
   docker run --rm -v file-manager-agent-files:/data:ro -v "${PWD}/backups:/backup" `
     alpine tar czf /backup/files.tgz -C /data .
   ```

   本机进程模式直接归档 `STORAGE_DIR` 指向的目录。

### 恢复

1. `docker compose stop web worker`，不要向正在写入的库或卷恢复。
2. 将数据库 dump 恢复到空的独立数据库（推荐 `file_agent_restore`），检查无误后把 `.env` 的 `DATABASE_URL` 指向它。避免对仍包含其他业务表的库使用 `--clean`。

   ```powershell
   docker run --rm -v "${PWD}/backups:/backup:ro" postgres:16 `
     env PGPASSWORD=$env:PGPASSWORD createdb -h 192.168.56.78 -U root file_agent_restore
   docker run --rm -v "${PWD}/backups:/backup:ro" postgres:16 `
     env PGPASSWORD=$env:PGPASSWORD pg_restore --no-owner `
     -h 192.168.56.78 -U root -d file_agent_restore /backup/file_agent.dump
   ```

3. 恢复到新的空文件卷：

   ```powershell
   docker volume create file-manager-agent-files-restore
   docker run --rm -v file-manager-agent-files-restore:/data `
     -v "${PWD}/backups:/backup:ro" alpine tar xzf /backup/files.tgz -C /data
   ```

   然后把 Compose 的 `kb_files.name` 指向恢复卷，或确认备份后将其内容恢复到原卷。
4. 启动 `web`，检查文档、状态和切片预览，再启动 `worker`。若已填写 OCR 密钥，启动时会再次执行 OCR 自检。

## 测试

测试需要独立的真实 PostgreSQL 测试库；集成测试会清空该库的 `kb.chunks`、`kb.documents`，绝不要把 `TEST_DATABASE_URL` 指向正式库。

```powershell
$env:TEST_DATABASE_URL = 'postgresql+psycopg://root:<TEST_PASSWORD>@192.168.56.78:5432/file_agent_test'
.\.venv\Scripts\python.exe -m pytest -q
```

测试覆盖四类真实样例解析、标题/表格/分块规则、损坏文件、过短结果、重复上传、文件清理、页面转义、两个并发 worker、僵尸任务回收与旧领取结果隔离。OCR 的固定图片协议和失败关闭由伪服务测试；真实服务商视觉接口需要填入有效 `OCR_API_KEY` 后通过 worker 启动自检验证。

## 目录

```text
app/                 FastAPI、模型、解析、切片、worker 与服务
app/static/          本地托管的 HTMX 2.0.8，不依赖 CDN
app/templates/       Jinja2 页面
migrations/          Alembic 迁移
tests/               pytest 测试与四类样例生成器
requirements.lock    全部依赖的精确版本锁
```
