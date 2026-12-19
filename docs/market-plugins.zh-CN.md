# 接入新市场

[English](market-plugins.md)

如果现有代码规则和数据源适配器覆盖目标市场，只需新增 `src/platform/markets/definitions/<id 小写>/market.yaml`。后端启动时会扫描市场定义，设置页和市场选择器直接读取已安装的市场。

## 用一份 YAML 跑通

1. 在开发环境中将[市场模板](../frontend/public/guides/market.example.yaml)复制到定义目录。示例使用 `ZZ` 和模拟上游参数，可用于验证市场加载和路由。

   ```sh
   mkdir -p src/platform/markets/definitions/zz
   cp -n frontend/public/guides/market.example.yaml src/platform/markets/definitions/zz/market.yaml
   ```

2. 接入真实市场时，把目录名和 `id` 一起替换为目标市场标识，再按下表填写市场信息、证券代码规则和已确认覆盖的行情来源。保留 `default_enabled: false`，由管理员在每个实例选择是否开启。
3. 从仓库根目录安装依赖并验证。测试会检查已安装定义的代码样例，并用模拟网络将模板的证券目录、搜索、报价和日 K 串起来。

   ```sh
   make setup-backend
   .venv/bin/python -m pytest -q tests/markets/test_market_registry.py
   ```

4. 用独立数据目录启动或重启本地后端，再运行 `make dev-web`。管理员打开「设置 → 市场与主货币」，确认新市场显示为关闭，开启后保存。启停立即生效，至少保留一个市场。

   ```sh
   DATA_DIR="$(mktemp -d)" make dev-api
   ```

   使用 Docker 部署时，基于包含市场定义的源码重新构建镜像，再用新镜像重建容器。定义随 `src/` 打包，实例偏好保存在数据目录。

## YAML 需要改哪里

| 字段 | 如何填写 |
| --- | --- |
| `schema`、`id`、`names` | `schema: 1`。ID 长度为 2–12 位，以大写英文字母开头，其余使用大写英文字母或数字，`ALL` 为保留值。目录名采用小写 ID。填写 `zh-CN` 和 `en-US` 名称。市场 ID、名称和可选 `aliases` 在不同市场间须保持唯一。 |
| `timezone`、`currency`、`asset_types` | 填写 IANA 时区、三字母原币和实际提供的品种。目前支持 `stock` 和 `etf`。 |
| `symbol`、`samples` | 定长数字代码选 `digits` 并填写 `width`，默认自动补零。字母开头的证券代码选 `ticker`。按需配置输入前缀和后缀。每个品种至少给出一个原始输入和标准代码，数字代码用引号保留前导零。 |
| `sources.catalog` | 复用东方财富目录时，填入真实覆盖目标市场的分区 `options.fs`。支持设置 `search_classes` 或 `search_labels` 来匹配该市场的实时搜索结果。目录有独立的 ETF 分区时，可在该分区指定 `asset_type: etf`。 |
| `sources.quote`、`sources.kline` | 只声明覆盖该市场且支持相应协议的数据源。新市场复用腾讯协议时，报价填 `options.prefix` 和 `options.layout`，日 K 填 `options.prefix`。在实例的数据源设置中管理启用状态、凭据和优先级。 |

可参考[港股定义](../src/platform/markets/definitions/hk/market.yaml)中的数字代码规则，或[美股定义](../src/platform/markets/definitions/us/market.yaml)中的字母代码规则。可选项和参数以[定义校验规则](../src/platform/markets/schema.py)为准。

## 哪些情况需要额外修改

| 需求 | 扩展位置 |
| --- | --- |
| 现有数据源无法提供目标市场的目录、报价或 K 线 | 目录接入修改 [PanWatch 证券目录](../src/platform/marketdata/stock_list.py)。行情协议在 [marketdata 数据源](../packages/marketdata/src/marketdata/vendors/)扩展。添加新供应商时按[贡献指南](../CONTRIBUTING.zh-CN.md#新增或修改行情数据源)补注册和模拟测试。 |
| 显示交易状态、运行交易日定时任务 | 在定义中写 `calendar.id` 和市场当地交易时段 `calendar.sessions`，增加 `src/platform/markets/calendars/<calendar.id>/<year>.yaml`。填写公告来源、休市日、提前收市和适用的交收例外。缺少有效年度日历时，相关工作日标记为未知。可参考[港股年度日历](../src/platform/markets/calendars/hk/2026.yaml)。 |
| 展示首页指数或提供研究基准 | 在同一份定义中填写 `indices` 和供应商指数代码。`benchmark` 引用本市场定义中已声明的指数。 |
| 在资产和盈亏汇总中折算新原币 | 在 [FX 服务](../src/platform/marketdata/fx_service.py)增加可用币对和测试。汇率缺失时保留原币金额，汇总标明覆盖不完整。市场原币来自 `currency`，当前主货币选项为 CNY、HKD、USD。若还要新增主货币选项，需扩展支持列表和折算测试。 |
| 支持模拟盘 | 仅在现有 `paper.policy` 与目标市场的成交和交收规则一致、交易日历已覆盖时声明该策略。新规则需要扩展[模拟盘](../src/modules/paper_trading/)和相应测试。 |

## 提交前验证真实市场

- 在隔离环境查询少量已知股票和 ETF。核对搜索分类、标准代码、原币、报价时间、成交量单位和日 K 日期。重点验证与其他市场同代码的标的是否独立。
- 用测试持仓验收启停。关闭市场后，持仓从默认列表和汇总隐藏，对应记录可在「已关闭市场」中查看。重新开启后确认持仓恢复到默认列表。如涉及新原币，再验证主货币折算和缺汇行为。
- 新市场未显示时，检查定义路径、目录名与 `id`、名称或别名冲突，并确认后端已重启。已显示但没有行情时，检查数据源启用状态和实际覆盖。模板测试使用模拟响应，真实数据覆盖需单独验证。
