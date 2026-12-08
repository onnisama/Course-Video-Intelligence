# 数据库 ER 图

当前覆盖 v0.1 的登录与退出（`FR-CRS-01` / `UC-CRS-01`）。表结构对应 [Alembic 0002 迁移](../../backend/alembic/versions/0002_auth_sessions.py)。[Issue #44](https://github.com/onnisama/Course-Video-Intelligence/issues/44) 记录需求和验收。HTTP 接口见 [OpenAPI 契约](openapi.yaml)。

## 账号与登录会话

```mermaid
erDiagram
    users ||..o{ login_sessions : "建立"

    users {
        uuid id PK
        varchar(128) username UK
        text password_hash "Argon2id 哈希"
        boolean is_active
    }

    login_sessions {
        uuid id PK
        uuid user_id FK
        varchar(64) token_digest UK "会话标识的 SHA-256 摘要"
        timestamptz expires_at
        timestamptz revoked_at "可空"
    }
```

- 一个账号可以有零个或多个会话，每个会话属于一个账号。`login_sessions.user_id` 引用 `users.id`，并建立 `ix_login_sessions_user_id` 索引。
- `revoked_at` 是图中唯一允许为空的字段。登录创建独立会话，默认八小时到期。退出填写当前会话的撤销时间，服务端校验账号状态、会话过期时间和撤销状态。
- 课程角色和资源访问权限由后续课程成员关系表达。登录接口返回账号 ID 和账号名。

## 更新方式

新增功能涉及表或关系时，先在对应 Issue 写清变更范围，再更新此图并关联设计评审。实现 PR 引用对应的设计，提交 Alembic 迁移和约束测试。图中使用实现采用的表名与列名。涉及接口变化时，同步更新 [OpenAPI 契约](openapi.yaml)。
