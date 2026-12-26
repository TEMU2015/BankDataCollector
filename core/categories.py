"""類別常數與商家關鍵字對照表（以 2025_Moneybook_明細.csv 與 Moneybook_明細_20261219_1.csv 為準）。

修改任何中文類別名稱時，只需調整本檔常數值即可自動套用至正規化、資料庫與儀表板。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

# ── 日常支出類別 ──────────────────────────────────────────────────────────────
CAT_FOOD = "飲食"
CAT_TRANSPORT = "交通"
CAT_HOUSING = "住家"
CAT_FEE = "費用/手續費"
CAT_CASH_EXPENSE = "現金消費"
CAT_SHOPPING = "購物"
CAT_LEARNING = "學習"
CAT_ENTERTAINMENT = "休閒娛樂"
CAT_DONATION = "捐款"
CAT_TELECOM = "電信費"
CAT_CLOTHING = "服飾"
CAT_MEDICAL = "醫療"
CAT_COSMETICS = "藥妝"
CAT_INSURANCE = "保險"

# ── 收入、回饋與退款類別 ──────────────────────────────────────────────────────
CAT_REWARD = "優惠回饋"
CAT_INTEREST = "利息所得"
CAT_DIVIDEND = "股利"
CAT_ALLOWANCE = "生活費"
CAT_SALARY = "薪資"
CAT_BONUS = "獎金"
CAT_PART_TIME = "兼職"
CAT_LOTTERY = "發票/彩券中獎"
CAT_REFUND = "交易退款"

CAT_PENSION = "退休金"

# ── 投資與內部移轉／帳務類別 ──────────────────────────────────────────────────
CAT_INVESTMENT = "投資買賣"
CAT_INVESTMENT_PROFIT = "投資獲利"
CAT_INTERNAL_TRANSFER = "帳戶互轉"
CAT_CONTINUE_PREV = "續上一筆"
CAT_DUPLICATE_DOWNLOAD = "重複下載交易"
CAT_CREDIT_CARD_PAYMENT = "繳信用卡費"
CAT_ETICKET_TOPUP = "電子票證加值"
CAT_FX_EXCHANGE = "外幣買賣"
CAT_TERM_DEPOSIT = "轉定存"
CAT_TERM_DEPOSIT_MATURITY = "定存到期"
CAT_PASS_THROUGH = "代收代付代轉"
CAT_REIMBURSEMENT = "代購充抵"

# ── 預設未分類 ────────────────────────────────────────────────────────────────
CAT_UNCATEGORIZED = "尚未分類"

# 所有類別清單（以常數引用）
ALL_CATEGORIES: tuple[str, ...] = (
    CAT_INTERNAL_TRANSFER,
    CAT_TRANSPORT,
    CAT_CONTINUE_PREV,
    CAT_FOOD,
    CAT_REWARD,
    CAT_INVESTMENT,
    CAT_INTEREST,
    CAT_HOUSING,
    CAT_FEE,
    CAT_CASH_EXPENSE,
    CAT_CREDIT_CARD_PAYMENT,
    CAT_ETICKET_TOPUP,
    CAT_DIVIDEND,
    CAT_SHOPPING,
    CAT_REFUND,
    CAT_PASS_THROUGH,
    CAT_ALLOWANCE,
    CAT_LEARNING,
    CAT_REIMBURSEMENT,
    CAT_SALARY,
    CAT_ENTERTAINMENT,
    CAT_DONATION,
    CAT_TELECOM,
    CAT_BONUS,
    CAT_FX_EXCHANGE,
    CAT_CLOTHING,
    CAT_MEDICAL,
    CAT_COSMETICS,
    CAT_PART_TIME,
    CAT_UNCATEGORIZED,
    CAT_LOTTERY,
    CAT_TERM_DEPOSIT,
    CAT_TERM_DEPOSIT_MATURITY,
    CAT_INSURANCE,
    CAT_INVESTMENT_PROFIT,
    CAT_DUPLICATE_DOWNLOAD,
    CAT_PENSION,
)

# 本身即屬於非消費調整（無須配對其他帳戶）
ALWAYS_NON_EXPENSE_CATEGORIES: frozenset[str] = frozenset(
    {
        CAT_CONTINUE_PREV,
        CAT_DUPLICATE_DOWNLOAD,
    }
)

# 屬於內部資金移轉或非消費性調整候選；
# 注意：單憑關鍵字或交易類別不可直接斷定為帳戶互轉，
# 必須搭配帳號配對、投資紀錄或繳費入帳等佐證確認（見 core/normalizer.py）。
INTERNAL_TRANSFER_CATEGORIES: frozenset[str] = frozenset(
    {
        CAT_INTERNAL_TRANSFER,
        CAT_CONTINUE_PREV,
        CAT_DUPLICATE_DOWNLOAD,
        CAT_CREDIT_CARD_PAYMENT,
        CAT_ETICKET_TOPUP,
        CAT_FX_EXCHANGE,
        CAT_TERM_DEPOSIT,
        CAT_TERM_DEPOSIT_MATURITY,
        CAT_PASS_THROUGH,
        CAT_REIMBURSEMENT,
    }
)


@dataclass(frozen=True)
class CategoryRule:
    """關鍵字自動分類規則。"""

    keyword: str
    category: str
    priority: int = 100
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None


# 優先自 config/categories.json 載入關鍵字規則作為單一來源（避免雙份維護）。
def _load_merchant_rules() -> tuple[CategoryRule, ...]:
    try:
        from core.config_store import get_categories_config

        raw_rules = get_categories_config().get("merchant_rules") or []
        parsed: list[CategoryRule] = []
        for item in raw_rules:
            if not isinstance(item, dict):
                continue
            kw = str(item.get("keyword") or "").strip()
            cat = str(item.get("category") or "").strip()
            if not kw or not cat:
                continue
            prio = int(item.get("priority", 100))
            min_amt = Decimal(str(item["min_amount"])) if item.get("min_amount") is not None else None
            max_amt = Decimal(str(item["max_amount"])) if item.get("max_amount") is not None else None
            parsed.append(CategoryRule(kw, cat, prio, min_amt, max_amt))
        if parsed:
            return tuple(parsed)
    except Exception:
        pass
    return _FALLBACK_MERCHANT_RULES


# 僅於 config/categories.json 無法讀取時作為保底
_FALLBACK_MERCHANT_RULES: tuple[CategoryRule, ...] = (
    # 1. 帳務與內部移轉（最高優先避免被誤判為消費）
    CategoryRule("續上一筆", CAT_CONTINUE_PREV, 5),
    CategoryRule("重複明細", CAT_DUPLICATE_DOWNLOAD, 5),
    CategoryRule("專案定期存款", CAT_TERM_DEPOSIT_MATURITY, 10),
    CategoryRule("自動加值", CAT_ETICKET_TOPUP, 10),
    CategoryRule("悠遊加值", CAT_ETICKET_TOPUP, 10),
    CategoryRule("ICASH 加值", CAT_ETICKET_TOPUP, 10),
    CategoryRule("金融卡加值服務", CAT_ETICKET_TOPUP, 10),
    CategoryRule("一卡通電支儲值", CAT_INTERNAL_TRANSFER, 10),
    CategoryRule("一卡通MONEY提領", CAT_INTERNAL_TRANSFER, 10),
    CategoryRule("台鐵加值自動售票機", CAT_ETICKET_TOPUP, 10),
    CategoryRule("信用卡款", CAT_CREDIT_CARD_PAYMENT, 10),
    CategoryRule("卡款扣繳", CAT_CREDIT_CARD_PAYMENT, 10),
    CategoryRule("信用卡費", CAT_CREDIT_CARD_PAYMENT, 10),
    CategoryRule("網路繳信用卡", CAT_CREDIT_CARD_PAYMENT, 10),
    CategoryRule("全國繳費網繳款", CAT_CREDIT_CARD_PAYMENT, 10),
    CategoryRule("本行自動轉帳繳款", CAT_CREDIT_CARD_PAYMENT, 10),
    CategoryRule("感謝您用網路銀行繳款", CAT_CREDIT_CARD_PAYMENT, 10),
    CategoryRule("跨行轉帳", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("門號跨轉", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("門號轉帳", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("網際轉", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("網路跨行轉帳", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("網銀跨行轉帳", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("網銀轉帳", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("網銀預約跨行轉帳", CAT_INTERNAL_TRANSFER, 12),
    CategoryRule("定期存款", CAT_TERM_DEPOSIT, 12),
    CategoryRule("結購外幣", CAT_FX_EXCHANGE, 12),
    CategoryRule("外幣結售", CAT_FX_EXCHANGE, 12),
    CategoryRule("網結購", CAT_FX_EXCHANGE, 12),
    CategoryRule("網銀外存", CAT_FX_EXCHANGE, 12),
    CategoryRule("存入日圓", CAT_FX_EXCHANGE, 12),
    CategoryRule("存入 日圓", CAT_FX_EXCHANGE, 12),
    CategoryRule("存入美元", CAT_FX_EXCHANGE, 12),
    CategoryRule("存入 美元", CAT_FX_EXCHANGE, 12),
    CategoryRule("JPY結售", CAT_FX_EXCHANGE, 12),
    CategoryRule("APP-悠遊卡加值機", CAT_ETICKET_TOPUP, 10),
    CategoryRule("愛金卡電支扣款", CAT_ETICKET_TOPUP, 10),
    CategoryRule("申購預扣 - 手續費", CAT_FEE, 12),
    # 2. 退款、投資、股利、利息、回饋、獎金、薪資
    CategoryRule("退貨", CAT_REFUND, 15),
    CategoryRule("退款", CAT_REFUND, 15),
    CategoryRule("錯誤更正", CAT_REFUND, 15),
    CategoryRule("年費優惠免收", CAT_REFUND, 15),
    CategoryRule("年費調減", CAT_REFUND, 15),
    CategoryRule("申購預扣", CAT_INVESTMENT, 15),
    CategoryRule("申購退還", CAT_INVESTMENT, 15),
    CategoryRule("存券匯撥", CAT_INVESTMENT, 15),
    CategoryRule("交割股款", CAT_INVESTMENT, 15),
    CategoryRule("預扣股款", CAT_INVESTMENT, 15),
    CategoryRule("證券定期", CAT_INVESTMENT, 15),
    CategoryRule("定期買股", CAT_INVESTMENT, 15),
    CategoryRule("劃撥交割", CAT_INVESTMENT, 15),
    CategoryRule("股票款", CAT_INVESTMENT, 15),
    CategoryRule("投資漲跌", CAT_INVESTMENT, 15),
    CategoryRule("基金贖回", CAT_INVESTMENT_PROFIT, 15),
    CategoryRule("基金買回", CAT_INVESTMENT_PROFIT, 15),
    CategoryRule("投資獲利", CAT_INVESTMENT_PROFIT, 15),
    CategoryRule("中獎發票儲值", CAT_LOTTERY, 12),
    CategoryRule("現金股息", CAT_DIVIDEND, 15),
    CategoryRule("現金股利", CAT_DIVIDEND, 15),
    CategoryRule("基金配息", CAT_DIVIDEND, 15),
    CategoryRule("股利", CAT_DIVIDEND, 18),
    CategoryRule("股息", CAT_DIVIDEND, 18),
    CategoryRule("VOO息", CAT_DIVIDEND, 15),
    CategoryRule("VOO 息", CAT_DIVIDEND, 15),
    CategoryRule("回饋加值", CAT_REWARD, 10),
    CategoryRule("現金回饋", CAT_REWARD, 15),
    CategoryRule("跨行現金存款回饋", CAT_REWARD, 15),
    CategoryRule("BT21行動支付加碼", CAT_REWARD, 15),
    CategoryRule("BT21電子帳單消費", CAT_REWARD, 15),
    CategoryRule("BT21消費", CAT_REWARD, 15),
    CategoryRule("UBEAR卡", CAT_REWARD, 15),
    CategoryRule("行動支付加碼", CAT_REWARD, 15),
    CategoryRule("網購加碼", CAT_REWARD, 15),
    CategoryRule("加值回饋金", CAT_REWARD, 15),
    CategoryRule("跨存優惠回饋", CAT_REWARD, 15),
    CategoryRule("JCB悠遊卡加值回饋金", CAT_REWARD, 15),
    CategoryRule("MEN GO", CAT_REWARD, 15),
    CategoryRule("熊本熊卡", CAT_REWARD, 15),
    CategoryRule("E POINT折抵", CAT_REWARD, 15),
    CategoryRule("MASTERCARDTRAVELREWARD", CAT_REWARD, 15),
    CategoryRule("點數折抵", CAT_REWARD, 15),
    CategoryRule("財金代發平台", CAT_REWARD, 15),
    CategoryRule("即時代發平台", CAT_REWARD, 15),
    CategoryRule("紅包平台", CAT_REWARD, 15),
    CategoryRule("轉帳超EASY", CAT_REWARD, 15),
    CategoryRule("蛇年金好運", CAT_REWARD, 15),
    CategoryRule("台灣PAY掃碼購物2%回饋", CAT_REWARD, 15),
    CategoryRule("BT21一般消費", CAT_REWARD, 15),
    CategoryRule("BT21新戶加碼", CAT_REWARD, 15),
    CategoryRule("R幣兌換金", CAT_REWARD, 15),
    CategoryRule("天天悠遊付", CAT_REWARD, 15),
    CategoryRule("開戶回饋金", CAT_REWARD, 15),
    CategoryRule("MD刷卡金", CAT_REWARD, 15),
    CategoryRule("天天發紅包", CAT_REWARD, 15),
    CategoryRule("紅包大放送", CAT_REWARD, 15),
    CategoryRule("中獎發票", CAT_LOTTERY, 15),
    CategoryRule("存款息", CAT_INTEREST, 18),
    CategoryRule("存款利息", CAT_INTEREST, 18),
    CategoryRule("活儲息", CAT_INTEREST, 18),
    CategoryRule("活存息", CAT_INTEREST, 18),
    CategoryRule("CREDIT INTEREST", CAT_INTEREST, 18),
    CategoryRule("JPY利息", CAT_INTEREST, 18),
    CategoryRule("利息存入", CAT_INTEREST, 18),
    CategoryRule("口袋帳戶", CAT_INTEREST, 20),
    CategoryRule("薪資", CAT_SALARY, 18),
    CategoryRule("薪  資", CAT_SALARY, 18),
    CategoryRule("獎學金", CAT_BONUS, 20),
    CategoryRule("貨款", CAT_PART_TIME, 20),
    # 3. 醫療與保險
    CategoryRule("國立成功大學醫學院附設醫院", CAT_MEDICAL, 20),
    CategoryRule("馬偕紀念醫院", CAT_MEDICAL, 20),
    CategoryRule("流感疫苗", CAT_MEDICAL, 20),
    CategoryRule("病歷申請", CAT_MEDICAL, 20),
    CategoryRule("國泰世紀產物保險", CAT_INSURANCE, 20),
    CategoryRule("產物保險", CAT_INSURANCE, 22),
    # 4. 餐飲例外（優先於台鐵交通關鍵字）
    CategoryRule("台鐵餐旅", CAT_FOOD, 20),
    CategoryRule("臺鐵餐旅", CAT_FOOD, 20),
    CategoryRule("鐵路餐廳", CAT_FOOD, 20),
    # 5. 交通
    CategoryRule("台灣鐵路", CAT_TRANSPORT, 25),
    CategoryRule("臺灣鐵路", CAT_TRANSPORT, 25),
    CategoryRule("國營臺灣鐵路", CAT_TRANSPORT, 25),
    CategoryRule("台鐵", CAT_TRANSPORT, 25),
    CategoryRule("臺鐵", CAT_TRANSPORT, 25),
    CategoryRule("高鐵", CAT_TRANSPORT, 25),
    CategoryRule("台灣高速鐵路", CAT_TRANSPORT, 25),
    CategoryRule("高雄輕軌", CAT_TRANSPORT, 25),
    CategoryRule("台北捷運", CAT_TRANSPORT, 25),
    CategoryRule("臺北捷運", CAT_TRANSPORT, 25),
    CategoryRule("捷運", CAT_TRANSPORT, 28),
    CategoryRule("微笑單車", CAT_TRANSPORT, 25),
    CategoryRule("YOUBIKE", CAT_TRANSPORT, 25),
    CategoryRule("府城客運", CAT_TRANSPORT, 25),
    CategoryRule("大都會客運", CAT_TRANSPORT, 25),
    CategoryRule("漢程汽車", CAT_TRANSPORT, 25),
    CategoryRule("興南客運", CAT_TRANSPORT, 25),
    CategoryRule("欣欣客運", CAT_TRANSPORT, 25),
    CategoryRule("和欣汽車客運", CAT_TRANSPORT, 25),
    CategoryRule("統聯汽車客運", CAT_TRANSPORT, 25),
    CategoryRule("和欣客運", CAT_TRANSPORT, 26),
    CategoryRule("統聯客運", CAT_TRANSPORT, 26),
    CategoryRule("巨業交通", CAT_TRANSPORT, 25),
    CategoryRule("中興巴士", CAT_TRANSPORT, 25),
    CategoryRule("大有巴士", CAT_TRANSPORT, 25),
    CategoryRule("光華巴士", CAT_TRANSPORT, 25),
    CategoryRule("55688", CAT_TRANSPORT, 28),
    CategoryRule("LINE GO", CAT_TRANSPORT, 28),
    CategoryRule("LINEGO", CAT_TRANSPORT, 28),
    CategoryRule("OSAKAMETRO", CAT_TRANSPORT, 26),
    CategoryRule("NANKAI", CAT_TRANSPORT, 26),
    CategoryRule("大都會", CAT_TRANSPORT, 28),
    CategoryRule("客運", CAT_TRANSPORT, 28),
    CategoryRule("公車", CAT_TRANSPORT, 28),
    CategoryRule("中油", CAT_TRANSPORT, 28),
    CategoryRule("停車", CAT_TRANSPORT, 28),
    # 5. 住家與電信
    CategoryRule("波波洗衣", CAT_HOUSING, 25),
    CategoryRule("波波投幣洗衣", CAT_HOUSING, 25),
    CategoryRule("乾洗店", CAT_HOUSING, 25),
    CategoryRule("宿舍電費", CAT_HOUSING, 25),
    CategoryRule("離宿電費", CAT_HOUSING, 25),
    CategoryRule("期末電費", CAT_HOUSING, 25),
    CategoryRule("寢室電費", CAT_HOUSING, 25),
    CategoryRule("遠傳電信費", CAT_TELECOM, 25),
    CategoryRule("遠傳電信", CAT_TELECOM, 26),
    CategoryRule("中華電信", CAT_TELECOM, 26),
    # 6. 費用／手續費
    CategoryRule("國外交易服務費", CAT_FEE, 25),
    CategoryRule("國外交易手續費", CAT_FEE, 25),
    CategoryRule("交易手續費", CAT_FEE, 25),
    CategoryRule("郵務支付", CAT_FEE, 25),
    CategoryRule("大友影印行", CAT_FEE, 25),
    CategoryRule("宏羚股份有限公司", CAT_FEE, 25),
    CategoryRule("戶政事務所", CAT_FEE, 25),
    CategoryRule("在學證明", CAT_FEE, 25),
    CategoryRule("成績單", CAT_FEE, 25),
    # 7. 飲食（高頻商店）
    CategoryRule("歐尼韓式飯捲", CAT_FOOD, 30),
    CategoryRule("周氏自助餐", CAT_FOOD, 30),
    CategoryRule("吉米食堂", CAT_FOOD, 30),
    CategoryRule("常春藤咖啡", CAT_FOOD, 30),
    CategoryRule("常春藤烘焙", CAT_FOOD, 30),
    CategoryRule("常春藤烘培", CAT_FOOD, 30),
    CategoryRule("常春藤麵包坊", CAT_FOOD, 30),
    CategoryRule("成曦廚房", CAT_FOOD, 30),
    CategoryRule("牧心餐坊", CAT_FOOD, 30),
    CategoryRule("牧南食坊", CAT_FOOD, 30),
    CategoryRule("MR.布魯", CAT_FOOD, 30),
    CategoryRule("宜華蛋餅", CAT_FOOD, 30),
    CategoryRule("御鍋燒", CAT_FOOD, 30),
    CategoryRule("哈胖育樂店", CAT_FOOD, 30),
    CategoryRule("阿三哥粥品", CAT_FOOD, 30),
    CategoryRule("LOUISA COFFEE", CAT_FOOD, 30),
    CategoryRule("路易莎", CAT_FOOD, 32),
    CategoryRule("再十鬆餅", CAT_FOOD, 30),
    CategoryRule("SUBWAY", CAT_FOOD, 30),
    CategoryRule("玖伍牛肉麵", CAT_FOOD, 30),
    CategoryRule("珍煮丹", CAT_FOOD, 30),
    CategoryRule("三商餐飲", CAT_FOOD, 30),
    CategoryRule("蘋果貓手工餅乾", CAT_FOOD, 30),
    CategoryRule("甘泉魚麵", CAT_FOOD, 30),
    CategoryRule("八方雲集", CAT_FOOD, 30),
    CategoryRule("糰GO", CAT_FOOD, 30),
    CategoryRule("松屋", CAT_FOOD, 30),
    CategoryRule("原型飯包", CAT_FOOD, 30),
    CategoryRule("黑盤PASTA", CAT_FOOD, 30),
    CategoryRule("馥奇手工餅乾", CAT_FOOD, 30),
    CategoryRule("連得堂", CAT_FOOD, 30),
    CategoryRule("米多一點", CAT_FOOD, 30),
    CategoryRule("建楓小吃店", CAT_FOOD, 30),
    CategoryRule("康達盛通", CAT_FOOD, 30),
    CategoryRule("LAWSON", CAT_FOOD, 32),
    CategoryRule("爭鮮", CAT_FOOD, 30),
    CategoryRule("煎餅王", CAT_FOOD, 30),
    CategoryRule("洛克爍克", CAT_FOOD, 30),
    CategoryRule("普諾麵包坊", CAT_FOOD, 30),
    CategoryRule("明新食品", CAT_FOOD, 30),
    CategoryRule("小南門傳統豆花", CAT_FOOD, 30),
    CategoryRule("巧之味", CAT_FOOD, 30),
    CategoryRule("倫敦派羅傑斯", CAT_FOOD, 30),
    CategoryRule("三胡町", CAT_FOOD, 30),
    CategoryRule("SUKIYA", CAT_FOOD, 30),
    CategoryRule("SEMEUR聖娜", CAT_FOOD, 30),
    CategoryRule("21風味館", CAT_FOOD, 30),
    CategoryRule("再吃兩口", CAT_FOOD, 30),
    CategoryRule("統一超商", CAT_FOOD, 32),
    CategoryRule("7-ELEVEN", CAT_FOOD, 32),
    CategoryRule("全家便利商店", CAT_FOOD, 32),
    CategoryRule("全家", CAT_FOOD, 34),
    CategoryRule("萊爾富", CAT_FOOD, 34),
    CategoryRule("全聯福利中心", CAT_FOOD, 30),
    CategoryRule("全聯", CAT_FOOD, 32),
    CategoryRule("四海遊龍", CAT_FOOD, 30),
    CategoryRule("家福股份有限公司", CAT_FOOD, 30),
    CategoryRule("家樂福", CAT_FOOD, 30),
    CategoryRule("星巴克", CAT_FOOD, 32),
    CategoryRule("台灣麥當勞", CAT_FOOD, 30),
    CategoryRule("麥當勞", CAT_FOOD, 32),
    CategoryRule("摩斯", CAT_FOOD, 32),
    CategoryRule("搗蛋貓早午餐", CAT_FOOD, 30),
    CategoryRule("新新生", CAT_FOOD, 30),
    CategoryRule("和德昌", CAT_FOOD, 30),
    CategoryRule("漢堡王", CAT_FOOD, 30),
    CategoryRule("BURGER KING", CAT_FOOD, 30),
    CategoryRule("億品鍋", CAT_FOOD, 30),
    CategoryRule("吉野家", CAT_FOOD, 30),
    CategoryRule("頂呱呱", CAT_FOOD, 30),
    CategoryRule("飯丸屋", CAT_FOOD, 30),
    CategoryRule("KFC", CAT_FOOD, 30),
    CategoryRule("派克雞排", CAT_FOOD, 30),
    # 8. 學習
    CategoryRule("CHATGPT", CAT_LEARNING, 30),
    CategoryRule("OPENAI", CAT_LEARNING, 32),
    CategoryRule("GOOGLE*COLAB", CAT_LEARNING, 30),
    CategoryRule("MS365", CAT_LEARNING, 30),
    CategoryRule("台灣知識庫", CAT_LEARNING, 30),
    CategoryRule("麗文校園書局", CAT_LEARNING, 30),
    CategoryRule("師範大學進修推廣", CAT_LEARNING, 30),
    CategoryRule("科學教育館", CAT_LEARNING, 30),
    CategoryRule("九乘九文具", CAT_LEARNING, 30),
    CategoryRule("光南大批發", CAT_LEARNING, 30),
    # 9. 藥妝與服飾
    CategoryRule("寶雅", CAT_COSMETICS, 30),
    CategoryRule("屈臣氏", CAT_COSMETICS, 30),
    CategoryRule("康是美", CAT_COSMETICS, 30),
    CategoryRule("優衣庫", CAT_CLOTHING, 30),
    CategoryRule("UNIQLO", CAT_CLOTHING, 30),
    CategoryRule("DECATHLON", CAT_CLOTHING, 30),
    CategoryRule("迪卡儂", CAT_CLOTHING, 30),
    CategoryRule("摩曼頓", CAT_CLOTHING, 30),
    CategoryRule("新象洗衣", CAT_CLOTHING, 30),
    CategoryRule("3C襪舍", CAT_CLOTHING, 30),
    # 10. 購物、休閒娛樂與捐款
    CategoryRule("新光三越", CAT_SHOPPING, 32),
    CategoryRule("遠東百貨", CAT_SHOPPING, 32),
    CategoryRule("三創生活園區", CAT_SHOPPING, 32),
    CategoryRule("南紡購物中心", CAT_SHOPPING, 32),
    CategoryRule("證件快照", CAT_SHOPPING, 32),
    CategoryRule("台灣教會公報社", CAT_SHOPPING, 30),
    CategoryRule("臺南市孔廟文化基金會", CAT_SHOPPING, 30),
    CategoryRule("101文具天堂", CAT_SHOPPING, 32),
    CategoryRule("小北百貨", CAT_SHOPPING, 32),
    CategoryRule("光榮鎖店", CAT_SHOPPING, 32),
    CategoryRule("茂訊電腦", CAT_SHOPPING, 32),
    CategoryRule("MOMO購物網", CAT_SHOPPING, 32),
    CategoryRule("富邦MOMO", CAT_SHOPPING, 32),
    CategoryRule("蝦皮", CAT_SHOPPING, 32),
    CategoryRule("PCHOME", CAT_SHOPPING, 32),
    CategoryRule("GOOGLE ONE", CAT_SHOPPING, 32),
    CategoryRule("BITWARDEN", CAT_SHOPPING, 32),
    CategoryRule("STEAMGAMES", CAT_ENTERTAINMENT, 32),
    CategoryRule("STEAM PURCHASE", CAT_ENTERTAINMENT, 32),
    CategoryRule("KLOOK", CAT_ENTERTAINMENT, 32),
    CategoryRule("LINE STORE", CAT_ENTERTAINMENT, 32),
    CategoryRule("奇美博物館", CAT_ENTERTAINMENT, 30),
    CategoryRule("威秀影城", CAT_ENTERTAINMENT, 30),
    CategoryRule("YOUTUBE", CAT_ENTERTAINMENT, 32),
    CategoryRule("順發3C", CAT_ENTERTAINMENT, 32),
    CategoryRule("東南旅行社", CAT_ENTERTAINMENT, 32),
    CategoryRule("深澳鐵道自行車", CAT_ENTERTAINMENT, 32),
    CategoryRule("臺灣史前文化博物館", CAT_ENTERTAINMENT, 30),
    CategoryRule("隆田文化", CAT_ENTERTAINMENT, 30),
    CategoryRule("報導者文化基金會", CAT_DONATION, 30),
    CategoryRule("南迴基金會", CAT_DONATION, 30),
    CategoryRule("恆春基督教醫院", CAT_DONATION, 30),
    CategoryRule("校友捐款", CAT_DONATION, 30),
    CategoryRule("外交部領事事務局", CAT_FEE, 25),
    # 11. 現金提款
    CategoryRule("晶片卡提款", CAT_CASH_EXPENSE, 35),
    CategoryRule("跨行提款", CAT_CASH_EXPENSE, 35),
    CategoryRule("無卡提款", CAT_CASH_EXPENSE, 35),
    CategoryRule("無卡跨提", CAT_CASH_EXPENSE, 35),
    CategoryRule("跨行無卡提優", CAT_CASH_EXPENSE, 35),
    CategoryRule("掌靜脈提款", CAT_CASH_EXPENSE, 35),
    CategoryRule("指靜脈提款", CAT_CASH_EXPENSE, 35),
    CategoryRule("自行提款", CAT_CASH_EXPENSE, 35),
)

MERCHANT_RULES: tuple[CategoryRule, ...] = _load_merchant_rules()
