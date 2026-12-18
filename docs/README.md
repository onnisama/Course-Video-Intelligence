# 文档索引

本文件是仓库课程文档的总入口，按课程阶段整理。项目概况、运行方式与部署说明见[根目录 README](../README.md)。

## 需求与分析

| 文档 | 内容 |
|---|---|
| [软件需求规约（SRS）](./srs/SRS.md) · [PDF](./srs/SRS.pdf) | 需求基线 v1.0：用户角色与权限、功能需求、非功能需求、约束条件与验收方式 |
| [需求追溯矩阵](./srs/需求追溯矩阵.md) | 21 条功能需求、21 个用例、4 条非功能需求到分析模型的追溯 |
| [全组用例图](./srs/全组用例图.png) · [drawio 源文件](./srs/全组用例图.drawio) | 四个模块的用例与参与者 |
| [需求调研与竞品分析报告](./research/课程视频平台需求调研与竞品分析报告.md) | 调研方法、用户画像、竞品分析与需求依据 |
| [分析模型源文件](../models/) | 全组类图、模块类图片段、状态图与顺序图的 PlantUML 源文件和 PNG 预览 |
| [阶段个人作业](./homework/) | 成员 A–D 在需求分析与建模阶段的个人记录 |

## 概要设计

| 文档 | 内容 |
|---|---|
| [概要设计规约](./design/概要设计规约.md) | 系统总体架构、核心业务流程、数据库与接口设计、非功能保障和架构选型 |
| [ADR-001 系统架构选型](./adr/ADR-001-系统架构选型.md) | 架构决策 D1–D7、备选方案、取舍、后果与演进路径 |
| [系统架构图](./design/系统架构图.png) · [PlantUML 源文件](./design/系统架构图.puml) | 系统逻辑架构与各模块数据流 |
| [数据库总体设计](./design/数据库总体设计.md) | 12 张表的字段、关系、关键约束、第三范式说明与工程权衡 |
| [数据库 ER 图](./design/数据库ER图.png) · [SVG 源文件](./design/数据库ER图.svg) | 全组数据库 ER 图（高清 PNG，适合课堂投屏） |
| [接口设计说明](./design/接口设计说明.md) | 38 个接口的权限、入参、出参、错误码与示例；v0.1 OpenAPI 契约见 `dev` 分支的 `docs/design/openapi.yaml` |

## 项目过程与规范

| 文档 | 内容 |
|---|---|
| [项目实施与协作说明](./project-implementation.md) | 课程要求落实、交付增量、目录约定、Issue/PR 流程与数据合规 |
| [工程实现规范](./engineering-guidelines.md) | 接口契约、后端、前端、数据库与测试的工程约定 |
| [团队角色与分工](./roles-and-responsibilities.md) | 成员角色、职责与任务分配 |
| [开发计划与分工](./development-plan-and-task-division.md) | 分版本开发计划与成员任务分工 |
| [AI 使用规约与使用记录](./AI-usage.md) | AI 使用边界、人工核验要求和真实使用记录 |

## 课程材料

- [课程要求目录](./requirements/)：教师发布的课程要求、各课讲义与对话材料。
- 关键要求：[软件工程课程设计要求（版本 2）](./requirements/软件工程课程设计要求-版本2.pdf)、[课堂形式与内容要求](./requirements/软件工程课程设计-课堂形式与内容要求-户现锋班.pdf)、[教学进度表](./requirements/户现锋-教学进度表-软件工程课程设计.pdf)。

## 测试与验收

测试计划与 v0.1 验收报告当前位于 `dev` 分支，随 v0.1 交付合入 `main` 后归档到 `docs/testing/`：

- [v0.1 测试计划（dev）](https://github.com/onnisama/Course-Video-Intelligence/blob/dev/docs/testing/v0.1-test-plan.md)
- [v0.1 验收报告目录（dev）](https://github.com/onnisama/Course-Video-Intelligence/blob/dev/docs/testing/v0.1-acceptance/README.md)