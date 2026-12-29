# Import watchlists and holdings

[English](portfolio-source-import.md) · [简体中文](portfolio-source-import.zh-CN.md)

Open **Holdings → Import**, select an external source, and upload the file. Review the preview, select the rows to apply, and confirm. To monitor an imported symbol, open the price alert form from the result and save a rule.

| Source | File | Destination |
| --- | --- | --- |
| TradingView | Watchlist TXT | Watchlist |
| Ghostfolio | PanWatch snapshot JSON | Holdings |
| IBKR | Activity Flex Open Positions CSV | Holdings |
| Futu | PanWatch snapshot JSON | Holdings |

PanWatch imports identifiable stocks and listed ETFs in enabled mainland China, Hong Kong, and US markets. Holdings require a positive quantity of up to eight decimal places and a unit cost in the instrument's currency. The preview flags unsupported or ambiguous rows. A recognized symbol with an unresolved cost can be added to the watchlist if the preview offers that option. A file can be up to 5 MiB with at most 1,000 rows. Select up to 100 changes at a time.

## TradingView

Open your TradingView watchlist and select **Advanced view → Download list as TXT**. Upload that file as a TradingView source. Supported prefixes are `SSE`, `SZSE`, `HKEX`, `NASDAQ`, `NYSE`, `AMEX`, and `NYSEARCA`. The preview shows section titles, existing symbols, and duplicate entries. New symbols are appended to the watchlist in file order. [TradingView watchlist export](https://www.tradingview.com/support/solutions/43000771546-watchlist-advanced-view-mode/)

To try the preview, save this listing as `watchlist.txt`.

```text
###Examples,SSE:600519,HKEX:700,NASDAQ:AAPL
```

## Ghostfolio

Download [the exporter](../scripts/export-portfolio-source.py) from the PanWatch version you are running. Use it in an interactive terminal with Python 3.11 or later on a device that can reach your Ghostfolio instance. Use HTTPS for a remote instance. HTTP is accepted on loopback.

```sh
python3 export-portfolio-source.py ghostfolio --url http://127.0.0.1:3333 --output ghostfolio-positions.json
```

Enter your Ghostfolio Security Token at the hidden prompt and select one account. Add `--bearer` to enter an existing Ghostfolio Bearer token. The session needs access to account values, portfolio details, and the account's exported activities. Upload the JSON the script creates. Ghostfolio's own activity backup uses a different file format. [Ghostfolio authentication and export](https://github.com/ghostfolio/ghostfolio#export-portfolio-data)

Position quantities come from Ghostfolio. The exporter derives a moving average unit cost from eligible same-currency purchases and sales when the resulting quantity reconciles with the snapshot. The calculation uses trade unit prices. Review it against your records. The exporter leaves the cost blank when the activity history cannot be reconciled or the cost basis is ambiguous.

## Interactive Brokers

1. In Client Portal, open **Statements & Reporting → Flex Queries** and create an **Activity Flex Query**. Enable only **Open Positions** and select **Summary**.
2. Choose CSV with a single English header row and one report date. Turn off extra header, trailer, and record wrappers. Use the actual account ID column.
3. Include Account ID, Report Date, Asset Class, Symbol, Currency, Quantity, Cost Basis Price, Side, Level of Detail, and at least one of Conid, Security ID, or ISIN. Include Listing Exchange when available. Description and Subcategory are optional.
4. Download the CSV and upload it to PanWatch. Confirm the listing if the preview asks you to choose a market. Check each target account and native unit cost before applying. [Flex Queries](https://www.interactivebrokers.com/campus/trading-lessons/client-portal-reporting/#ibkr-flex-queries) · [Open Positions fields](https://www.ibkrguides.com/reportingreference/reportguide/open%20positionsfq.htm)

Example using a synthetic account and cost.

```csv
ClientAccountID,ReportDate,AssetClass,Symbol,CurrencyPrimary,Quantity,CostBasisPrice,Side,LevelOfDetail,Conid
U1000001,20261228,STK,AAPL,USD,2.5,125,LONG,Summary,265598
```

## Futu OpenD

Start and sign in to the official OpenD app. Run [the exporter](../scripts/export-portfolio-source.py) on the same computer with Python 3.11 or later and the Futu SDK. [OpenD setup](https://openapi.futunn.com/futu-api-doc/en/quick/opend-base.html) · [Python SDK setup](https://openapi.futunn.com/futu-api-doc/en/quick/demo.html)

```sh
python3 -m pip install futu-api
python3 export-portfolio-source.py futu --output futu-positions.json
```

Add `--port` if local OpenD uses a port other than 11111. Select an active real Futu securities account and upload the output JSON. The exporter uses the native-currency average cost when available and valid. Futu documents OpenD 9.2.5208 or later for `average_cost`. Verify the field in your account preview. [Futu position fields](https://openapi.futunn.com/futu-api-doc/en/trade/get-position-list.html)

## Reimport and manage accounts

- Use a new output filename for each exported snapshot. Preview the latest file before applying changes. Older files cannot replace newer applied holdings. Review the warning for a corrected same-date IBKR report.
- Each source account links to a dedicated PanWatch account. Use one source for each brokerage account to avoid double counting. Holdings missing from a later file stay in PanWatch. Manage or close them from the holdings page.
- Use **Detach** in the preview to suspend the account mapping. The account and holdings remain available. A later import can explicitly reconnect the mapping.
- Keep your files private. Ghostfolio credentials are entered in the local exporter, and Futu login happens in OpenD. PanWatch receives the file you choose to upload to your instance.
