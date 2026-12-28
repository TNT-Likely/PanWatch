# 导入自选和持仓

[English](portfolio-source-import.md) · [简体中文](portfolio-source-import.zh-CN.md)

打开「持仓 → 导入」，选择外部来源并上传文件。查看预览、勾选要应用的行，再确认导入。导入后可从结果页打开价格提醒表单，核对条件并保存规则。

| 来源 | 文件 | 导入到 |
| --- | --- | --- |
| TradingView | 自选 TXT | 自选 |
| Ghostfolio | PanWatch 持仓快照 JSON | 持仓 |
| 盈透 IBKR | Activity Flex Open Positions CSV | 持仓 |
| 富途 | PanWatch 持仓快照 JSON | 持仓 |

支持已启用的 A 股、港股和美股市场中可识别的股票和场内 ETF。持仓需要正数股数和标的原币单位成本，股数最多八位小数。预览会标出不支持或身份不明确的行。标的可识别但成本待核对时，如果预览提供选项，可只加入自选。文件最多 5 MiB、1,000 行，每次最多确认 100 条变更。

## TradingView

打开 TradingView 自选列表，在「高级视图」选择 **Download list as TXT**，下载并上传文件。支持 `SSE`、`SZSE`、`HKEX`、`NASDAQ`、`NYSE`、`AMEX` 和 `NYSEARCA` 前缀。预览保留文件的分段标题，并显示已有标的和重复项。新增标的按文件顺序追加到自选。 [TradingView 自选导出](https://www.tradingview.com/support/solutions/43000771546-watchlist-advanced-view-mode/)

可以把这段内容保存为 `watchlist.txt`，试用预览。

```text
###示例,SSE:600519,HKEX:700,NASDAQ:AAPL
```

## Ghostfolio

下载与你使用的 PanWatch 版本对应的[导出脚本](../scripts/export-portfolio-source.py)。在能访问 Ghostfolio 实例的电脑上，使用 Python 3.11 或以上版本，在交互式终端运行。远程实例使用 HTTPS，回环地址可以使用 HTTP。

```sh
python3 export-portfolio-source.py ghostfolio --url http://127.0.0.1:3333 --output ghostfolio-positions.json
```

在隐藏输入提示中输入 Ghostfolio 的 Security Token，然后选择一个账户。已有 Ghostfolio Bearer Token 时加 `--bearer` 并按提示输入。会话需要能读取账户数值、组合详情和该账户的活动导出。上传脚本生成的 JSON，Ghostfolio 界面下载的活动备份使用另一种文件格式。 [Ghostfolio 鉴权与导出](https://github.com/ghostfolio/ghostfolio#export-portfolio-data)

持仓数量来自 Ghostfolio。符合条件的同币种买卖记录能和快照数量对账时，脚本按交易单价计算移动加权平均成本。请与自己的记录核对。历史无法对账或成本口径不明确时，脚本留空成本。

## 盈透 IBKR

1. 在 Client Portal 打开 **Statements & Reporting → Flex Queries**，新建 **Activity Flex Query**。仅选 **Open Positions**，明细级别设为 **Summary**。
2. 输出带一行英文表头的 CSV，使用同一个报告日。关闭额外的文件头尾及记录包裹，保留实际账户 ID 列。
3. 字段包含 Account ID、Report Date、Asset Class、Symbol、Currency、Quantity、Cost Basis Price、Side、Level of Detail，另选 Conid、Security ID 或 ISIN 至少一列。有 Listing Exchange 时也可选。Description 和 Subcategory 可选。
4. 下载并上传报表。若预览要求选择市场，对照上游账户确认上市地。应用前检查各目标账户及原币单位成本。 [盈透 Flex 报表](https://www.interactivebrokers.com/campus/trading-lessons/client-portal-reporting/#ibkr-flex-queries) · [Open Positions 字段](https://www.ibkrguides.com/reportingreference/reportguide/open%20positionsfq.htm)

下例使用合成账户与成本。

```csv
ClientAccountID,ReportDate,AssetClass,Symbol,CurrencyPrimary,Quantity,CostBasisPrice,Side,LevelOfDetail,Conid
U1000001,20261228,STK,AAPL,USD,2.5,125,LONG,Summary,265598
```

## 富途 OpenD

在电脑上启动官方 OpenD 并完成登录。在同一台电脑安装富途 SDK，使用 Python 3.11 或以上版本运行[导出脚本](../scripts/export-portfolio-source.py)。 [OpenD 安装](https://openapi.futunn.com/futu-api-doc/quick/opend-base.html) · [Python SDK 安装](https://openapi.futunn.com/futu-api-doc/quick/demo.html)

```sh
python3 -m pip install futu-api
python3 export-portfolio-source.py futu --output futu-positions.json
```

OpenD 使用其他端口时，加 `--port` 参数。按提示选择启用中的富途实盘证券账户，然后上传生成的 JSON。脚本使用有效的原币平均成本。富途文档要求 OpenD 9.2.5208 或以上版本才能提供 `average_cost`。请按实际账户预览核对。 [富途持仓字段](https://openapi.futunn.com/futu-api-doc/trade/get-position-list.html)

## 重复导入与账户管理

- 每次导出使用新的本机文件名。上传最新文件后先核对变化，再应用。旧快照不能覆盖已应用的新持仓，盈透同日报表修订以预览提示为准。
- 来源账户关联到专用的 PanWatch 账户。同一个券商账户选择一个来源，避免重复计入。新文件漏列的仓位依然可以在持仓页管理。需要清仓时使用原有持仓操作。
- 预览中的「解除绑定」可暂停来源映射，保留账户和仓位。之后导入时可明确选择恢复关联。
- 导出文件包含金融数据，请自行妥善保存。Ghostfolio 凭证在本机脚本中输入，富途登录在 OpenD 完成。PanWatch 接收你选择上传到自己实例的文件。
