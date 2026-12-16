# 接入市场

PanWatch 从 `src/platform/markets/definitions/*/market.yaml` 加载内置市场及其他市场定义。证券代码规则和上游适配器可复用时，接入只需在 `definitions/<id 小写>/market.yaml` 添加一份定义。可参考[港股定义](../src/platform/markets/definitions/hk/market.yaml)。

## 最少需要填哪些字段

| 字段 | 内容 |
| --- | --- |
| `schema`、`id`、`names` | `schema` 为 `1`。ID 用大写英文字母和数字，目录名用对应的小写。提供 `zh-CN` 和 `en-US` 名称 |
| `timezone`、`currency`、`asset_types` | IANA 时区、三字母原币和支持的品种。品种目前支持 `stock` 和 `etf` |
| `symbol`、`samples` | 选择补零数字或字母数字代码规则。每种品种至少提供一个输入与标准代码样例 |
| `sources.catalog` | 东方财富列表分区 `fs`，可选实时搜索用的 `search_classes`。确保分区、搜索分类和代码规则都与目标市场匹配 |
| `sources.quote`、`sources.kline` | 按实际覆盖声明供应商。新市场复用腾讯协议时，报价指定 `prefix` 和 `layout`，日线指定 `prefix`。用户仍从数据源设置管理启用状态和优先级 |

省略 `default_enabled` 即可，新定义部署后会出现在「设置 → 市场与主货币」，管理员开启后才会用于搜索、报价与持仓。安装定义需要重启服务，设置页的用户开关即时生效。禁用或移除定义时，持仓数据和标的引用留存。

## 何时多改文件

- 需要开市状态或定时执行时，在定义填 `calendar`，并在 `src/platform/markets/calendars/<calendar.id>/<year>.yaml` 配置日历。记录发布来源、休市日、提前收市及必要的交收例外。缺失年份的工作日保持未知。
- 需要首页指数或个股研究基准时，在 `indices` 声明标的代码和上游指数符号。`benchmark` 引用同一市场已声明的指数。指数行情与同代码证券分开。
- 新原币没有可用汇率路径时，可以查看原币持仓。需要在总资产中折算时给[汇率服务](../src/platform/marketdata/fx_service.py)增加币对来源与测试。主货币选项独立于市场启停。
- 现有供应商协议或交易规则无法覆盖时，在对应模块实现可复用适配。数据源凭据、代理和优先级从实例设置读取。

## 验证

在安装项目依赖的源码环境运行以下测试。

```sh
python -m pytest -q tests/markets/test_market_registry.py
python -m pytest -q packages/marketdata/tests/
```

测试自动遍历市场样例，并用临时市场验证只增加一份定义即可走通目录、搜索、原币报价和日 K。接入真实市场时，用隔离环境查询少量真实代码，人工核对原币、时间、分类、成交量单位和日期覆盖。重新启停市场后，核对同代码的其他市场结果及原持仓数据。
