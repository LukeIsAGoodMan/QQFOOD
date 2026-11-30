"""分类（2026-11-29 老板重新定的）。

一、库存商品分类：只有成本类货品进库存 —— 肉类 / 蔬菜 / 调料 / 冻货（+ 未分类 兜底）。
    冻货 = 面点、奶黄包、丸子等冷冻转卖货（多半从多伦多 / 温哥华 / Vatee 转运来）；
    干货 = 史努比奶茶瓶等常温转卖货（多半在国内干柜里转运来）；采购时按采购单分类记成本。
    调料既转卖又自己腌肉用：一个商品一份库存，发给客户就是转卖，生产领料就是自用，不用提前分。
    包材、办公用品、机器、设备不进库存，记在「场地与物资」里（采购的日常开销行）。

二、采购单分类（PO.category）：
    cogs_meat 肉类成本 / cogs_vege 蔬菜成本 / cogs_seasoning 调料成本  —— 买来生产或转卖，进库存，算成本
    transportation 运输费 / daily_expense 日常开销                       —— 只记钱，不进库存
    转运订单（多伦多 / 温哥华发来的货）不是采购：走调拨，只记数量不记成本。

三、日常开销的物资类型：场地建设 / 设备 / 生产材料 / 机器 / 办公用品。

旧数据的分类照样认：原料肉→肉类，原料菜→蔬菜，干货→调料（香料汤料等）；
生产用品 / 公司用品 / 生产机器 不再是库存分类（返回 None，调用方提示改记物资）。
"""
import re

SKU_CATEGORIES = ["肉类", "蔬菜", "调料", "冻货", "干货"]
UNCATEGORIZED = "未分类"
ALL = SKU_CATEGORIES + [UNCATEGORIZED]
FOOD = set(SKU_CATEGORIES)  # 库存里都是食品：收货 / 盘点要 Lot（追溯）
OLD_NON_STOCK = {"生产用品", "公司用品", "生产机器", "包材", "耗材", "设备", "办公用品", "日常用品"}

# ---------- 采购单分类 ----------
PO_CATEGORIES = {
    "cogs_meat": "肉类成本 COGS-Meat",
    "cogs_vege": "蔬菜成本 COGS-Vege",
    "cogs_seasoning": "调料成本 COGS-Seasoning",
    "transportation": "运输费 Transportation",
    "daily_expense": "日常开销 Daily Expense",
}
COGS = {"cogs_meat", "cogs_vege", "cogs_seasoning"}
EXPENSE = {"transportation", "daily_expense"}
SKU_TO_COGS = {"肉类": "cogs_meat", "蔬菜": "cogs_vege", "调料": "cogs_seasoning"}
COGS_TO_SKU = {v: k for k, v in SKU_TO_COGS.items()}

_PO_SYN = {
    "cogs_meat": "cogs_meat", "cogs-meat": "cogs_meat", "meat": "cogs_meat", "肉": "cogs_meat", "肉类": "cogs_meat", "肉类成本": "cogs_meat",
    "原料肉": "cogs_meat",
    "cogs_vege": "cogs_vege", "cogs-vege": "cogs_vege", "cogs_veg": "cogs_vege", "vege": "cogs_vege", "veg": "cogs_vege",
    "vegetable": "cogs_vege", "菜": "cogs_vege", "蔬菜": "cogs_vege", "蔬菜成本": "cogs_vege", "原料菜": "cogs_vege",
    "cogs_seasoning": "cogs_seasoning", "cogs-seasoning": "cogs_seasoning", "seasoning": "cogs_seasoning", "spice": "cogs_seasoning",
    "调料": "cogs_seasoning", "调料成本": "cogs_seasoning", "香料": "cogs_seasoning",
    "transportation": "transportation", "transport": "transportation", "freight": "transportation", "shipping": "transportation",
    "运输": "transportation", "运输费": "transportation", "运费": "transportation", "物流": "transportation",
    "daily_expense": "daily_expense", "daily-expense": "daily_expense", "expense": "daily_expense", "daily expense": "daily_expense",
    "日常开销": "daily_expense", "开销": "daily_expense", "费用": "daily_expense", "日常用品": "daily_expense", "设备": "daily_expense",
    "耗材": "daily_expense", "办公用品": "daily_expense",
}


def normalize_po_category(v) -> str | None:
    c = str(v or "").strip()
    if c in PO_CATEGORIES:
        return c
    for k, lab in PO_CATEGORIES.items():
        if c == lab:
            return k
    return _PO_SYN.get(c) or _PO_SYN.get(c.lower())


def po_category_label(v) -> str:
    return PO_CATEGORIES.get(v or "", v or "")


# ---------- 物资类型（日常开销行） ----------
ASSET_TYPES = ["场地建设", "设备", "生产材料", "机器", "办公用品"]
_ASSET_SYN = {"场地建设": "场地建设", "场地": "场地建设", "装修": "场地建设", "维修": "场地建设", "维修材料": "场地建设", "建设": "场地建设",
              "设备": "设备", "equipment": "设备", "生产材料": "生产材料", "材料": "生产材料", "包材": "生产材料", "生产用品": "生产材料",
              "耗材": "生产材料", "packaging": "生产材料", "机器": "机器", "生产机器": "机器", "machine": "机器",
              "办公用品": "办公用品", "公司用品": "办公用品", "office": "办公用品", "文具": "办公用品", "": ""}
_ASSET_KW = [
    ("办公用品", r"打印机|复印机|打印|墨盒|纸张|文具|电脑|显示器|路由器|printer|ink|office|laptop|monitor"),
    ("机器", r"切肉机|绞肉机|切丁机|真空机|包装机|封口机|打包机|搅拌机|滚揉机|机$|机器|slicer|grinder|dicer|vacuum|sealer|machine"),
    ("设备", r"冰箱|冰柜|冷库|货架|推车|叉车|秤|台秤|不锈钢台|工作台|热水器|空调|风扇|freezer|fridge|cooler|rack|cart|scale|table"),
    ("办公用品", r"笔|paper|pen"),
    ("生产材料", r"袋|箱|盒|膜|手套|围裙|帽|口罩|标签|胶带|纸箱|保鲜|bag|box|carton|film|glove|apron|label|tape|wrap"),
    ("场地建设", r"油漆|水管|电线|灯|螺丝|木板|地板|瓷砖|门|锁|插座|paint|pipe|wire|light|lamp|screw|lumber|tile|door|lock|outlet"),
]


def normalize_asset_type(v) -> str | None:
    c = str(v or "").strip()
    return _ASSET_SYN.get(c) if c in _ASSET_SYN else _ASSET_SYN.get(c.lower())


def guess_asset_type(name: str) -> str:
    n = (name or "").lower()
    for t, kw in _ASSET_KW:
        if re.search(kw, n):
            return t
    return ""


# ---------- 库存商品分类 ----------
_SYN = {
    "肉类": "肉类", "肉": "肉类", "原料肉": "肉类", "meat": "肉类", "rawmeat": "肉类", "raw meat": "肉类", "cogs_meat": "肉类",
    "蔬菜": "蔬菜", "菜": "蔬菜", "原料菜": "蔬菜", "vegetable": "蔬菜", "vegetables": "蔬菜", "produce": "蔬菜", "veg": "蔬菜",
    "vege": "蔬菜", "cogs_vege": "蔬菜",
    "调料": "调料", "调味": "调料", "调味料": "调料", "香料": "调料", "辅料": "调料", "调料辅料": "调料",
    "干货": "干货", "常温": "干货", "dry": "干货", "drygoods": "干货", "dry goods": "干货",
    "seasoning": "调料", "spice": "调料", "spices": "调料", "sauce": "调料", "cogs_seasoning": "调料",
    "冻货": "冻货", "冷冻": "冻货", "冻品": "冻货", "frozen": "冻货", "bakery": "冻货", "面点": "冻货", "点心": "冻货",
    "未分类": UNCATEGORIZED, "": UNCATEGORIZED,
}

_KW = {
    "肉类": r"肉|鸡|猪|牛|羊|鸭|鹅|排骨|鸡翅|鸡腿|五花|梅头|里脊|腩|虾|鱼|丸|meat|chicken|pork|beef|lamb|duck|rib|wing|thigh|breast|belly|butt|shrimp|fish|ball",
    "蔬菜": r"菜|葱|姜|蒜|椒|萝卜|瓜|茄|菇|笋|芹|韭|薯|豆芽|番茄|vegetable|onion|garlic|ginger|cabbage|pepper|carrot|potato|mushroom|scallion|celery",
    "调料": r"汤料|底料|火锅|调料|调味|香料|酱|粉|盐|糖|醋|料酒|八角|花椒|桂皮|孜然|sauce|paste|soup ?base|spice|season|salt|sugar|vinegar",
}


def _hit(kind: str, name: str) -> bool:
    return bool(re.search(_KW[kind], (name or "").lower()))


def guess(name: str, old: str = "") -> str:
    """按品名（和旧分类）猜分类；猜不出就是未分类，宁可让人点一下也不乱归。"""
    if old in ("原料肉",):
        return "肉类"
    if old in ("原料菜",):
        return "蔬菜"
    if old in ("冻货", "冷冻", "冻品", "frozen"):
        return "冻货"
    if old == "干货":
        return "干货"
    for k in ("肉类", "蔬菜", "调料"):
        if _hit(k, name):
            return k
    return UNCATEGORIZED


def normalize(cat, name: str = "") -> str | None:
    """把输入的分类转成三类之一（或未分类）。物资类（包材、机器…）或认不出来返回 None（调用方报错）。"""
    c = str(cat or "").strip()
    if c in ("原料", "成品"):
        return guess(name, c)
    return _SYN.get(c) or _SYN.get(c.lower())


def not_stock_hint(cat) -> str:
    c = str(cat or "").strip()
    if c in OLD_NON_STOCK or normalize_asset_type(c):
        return f"「{c}」不进库存：包材、办公用品、机器、设备记在「场地与物资」（采购选 日常开销）"
    return f"分类需为 {' / '.join(SKU_CATEGORIES)}"


# ---------- 业务线（财务分开算） ----------
SEGMENTS = {"597": "597 自营", "transit": "转运代销（干柜 / 冻货 / Vatee）"}
_SEG_DEFAULT = {"肉类": "597", "蔬菜": "597", "调料": "597", "冻货": "transit", "干货": "transit"}


def segment_of(sku) -> str:
    """商品属于哪条业务线：商品上设了就用设的，否则按分类（肉菜调料 = 597，冻货干货 = 转运代销）。"""
    if sku is None:
        return "597"
    return sku.segment if sku.segment in SEGMENTS else _SEG_DEFAULT.get(sku.category, "597")
