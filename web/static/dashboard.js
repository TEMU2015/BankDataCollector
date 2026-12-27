let __DASH_DATA__ = JSON.parse(document.getElementById("dashboard-data").textContent);
let ACCOUNTS_DATA = __DASH_DATA__.accounts || [];
let RAW_TX_DATA = __DASH_DATA__.transactions || [];
let MERGED_TX_DATA = __DASH_DATA__.merged_transactions || RAW_TX_DATA;
let ALL_CATEGORIES = __DASH_DATA__.all_categories || [];
let BUILTIN_RULES = __DASH_DATA__.builtin_rules || [];
let CUSTOM_RULES = __DASH_DATA__.custom_rules || [];
let SECURITIES_DATA = __DASH_DATA__.securities || { accounts: [], positions: [], settlements: [], trades: [], profit_loss: [] };
let BANK_DATA = __DASH_DATA__.bank || { accounts: [], transactions: [] };
let BANKS_CONFIG = __DASH_DATA__.banks_config || { banks: [], institution_short_names: {} };
let EPAYMENTS_CONFIG = __DASH_DATA__.e_payments_config || { providers: [] };
let CATEGORY_GROUPS = __DASH_DATA__.category_groups || {};
let CODE_MAP = __DASH_DATA__.code_map || {};
let CAN_UNDO_TRIP = Boolean(__DASH_DATA__.can_undo_trip_link);
let LAST_TRIP_ACTION = __DASH_DATA__.last_trip_action || null;
let ACTIVE_PAGE = __DASH_DATA__.active_page || "overview";
let SELECTED_ACCOUNT_ID = __DASH_DATA__.selected_account_id !== null && __DASH_DATA__.selected_account_id !== undefined
  ? Number(__DASH_DATA__.selected_account_id)
  : null;
const UNCATEGORIZED_LABEL = __DASH_DATA__.uncategorized_label || "";
const IS_EDITABLE = Boolean(__DASH_DATA__.editable);
const CSRF_TOKEN = __DASH_DATA__.csrf_token || "";
const IS_FILE_PROTOCOL = window.location.protocol === "file:";

let TX_VIEW_TAB = "all";
let currentEditingTx = null;
let currentEditMode = "general";
let pendingLinkTx = null;
let editingCustomRuleId = null;
let toastTimer = null;
let ruleToastTimer = null;

function toHalfWidth(str) {
  return String(str ?? "")
    .replace(/\u3000/g, " ")
    .replace(/[\uFF01-\uFF5E]/g, ch => String.fromCharCode(ch.charCodeAt(0) - 0xFEE0));
}

function esc(str) {
  return toHalfWidth(str).replace(/[&<>"']/g, s => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[s]));
}

function fmtMoney(val, showSign = false) {
  if (val === null || val === undefined || val === "") return "—";
  const num = Number(val);
  const abs = Math.abs(num).toLocaleString("zh-TW");
  if (!showSign) return `NT$ ${abs}`;
  if (num < 0) return `-NT$ ${abs}`;
  if (num > 0) return `+NT$ ${abs}`;
  return "NT$ 0";
}

function fmtTime(val) {
  return String(val || "").replace("T", " ");
}

function fmtTimeWithWeekday(val) {
  const s = fmtTime(val).trim();
  if (!s) return "—";
  const m = s.match(/^(\d{4})[-/](\d{2})[-/](\d{2})(?:\s+(\d{2}:\d{2}(?::\d{2})?))?/);
  if (!m) return s;
  const dt = new Date(`${m[1]}-${m[2]}-${m[3]}T00:00:00`);
  const wd = isNaN(dt) ? "" : ` (${["日","一","二","三","四","五","六"][dt.getDay()]})`;
  return `${m[1]}-${m[2]}-${m[3]}${wd}${m[4] ? ` ${m[4]}` : ""}`;
}

function getInstColorKey(instName) {
  const s = String(instName || "");
  if (/郵政|郵局/.test(s)) return "post";
  if (/京城|KTB/i.test(s)) return "ktb";
  if (/新光|SKBANK/i.test(s)) return "skbank";
  if (/一卡通|iPASS/i.test(s)) return "ipass";
  if (/悠遊|EasyCard/i.test(s)) return "easycard";
  if (/愛金|icash/i.test(s)) return "icash";
  if (/證券|永豐金/.test(s)) return "sec";
  return "";
}

const INST_SHORT_NAMES = {
  "臺灣銀行": "臺銀",
  "臺灣土地銀行": "土銀",
  "合作金庫商業銀行": "合庫",
  "第一商業銀行": "一銀",
  "華南商業銀行": "華南",
  "彰化商業銀行": "彰化",
  "上海商業儲蓄銀行": "上海",
  "台北富邦商業銀行": "富邦",
  "國泰世華商業銀行": "國泰",
  "臺灣中小企業銀行": "臺企",
  "京城商業銀行": "京城",
  "中華郵政（郵局）": "郵局",
  "聯邦商業銀行": "聯邦",
  "遠東國際商業銀行": "遠東",
  "元大商業銀行": "元大",
  "永豐商業銀行": "永豐",
  "玉山商業銀行": "玉山",
  "凱基商業銀行": "凱基",
  "台新國際商業銀行": "台新",
  "中國信託商業銀行": "中信",
  "將來商業銀行": "將來",
  "連線商業銀行": "連線",
  "樂天國際商業銀行": "樂天",
  "永豐金證券": "永豐金",
  "EasyCard 悠遊卡": "悠遊卡",
  "iPASS 一卡通": "一卡通",
  "icash 2.0": "愛金卡",
};
if (BANKS_CONFIG && Array.isArray(BANKS_CONFIG.banks)) {
  for (const b of BANKS_CONFIG.banks) {
    if (b && b.name && b.short_name) INST_SHORT_NAMES[b.name] = b.short_name;
  }
}
if (BANKS_CONFIG && BANKS_CONFIG.institution_short_names) {
  Object.assign(INST_SHORT_NAMES, BANKS_CONFIG.institution_short_names);
}

function getBankCatalog() {
  if (BANKS_CONFIG && Array.isArray(BANKS_CONFIG.banks) && BANKS_CONFIG.banks.length) {
    return BANKS_CONFIG.banks;
  }
  return [];
}

function populateBankDatalists() {
  const codeList = document.getElementById("bankCodeDatalist");
  const nameList = document.getElementById("bankNameDatalist");
  const banks = getBankCatalog();
  if (codeList) {
    codeList.innerHTML = banks
      .map(b => `<option value="${esc(b.code)}">${esc(b.code)} ${esc(b.name)}</option>`)
      .join("");
  }
  if (nameList) {
    nameList.innerHTML = banks
      .map(b => `<option value="${esc(b.name)}">${esc(b.code)} ${esc(b.short_name || "")}</option>`)
      .join("");
  }
}

function getShortInstitutionName(instName) {
  const full = String(instName || "").trim();
  if (!full) return "—";
  if (INST_SHORT_NAMES[full]) return INST_SHORT_NAMES[full];
  return full
    .replace(/（.*?）|\(.*?\)/g, "")
    .replace(/(國際商業銀行|商業儲蓄銀行|商業銀行)$/, "")
    .replace(/(綜合證券)$/, "證券")
    .trim() || full;
}

function formatBankRawPipe(rawJson) {
  if (!rawJson) return "";
  try {
    const parsed = JSON.parse(rawJson);
    if (Array.isArray(parsed)) {
      const lines = parsed.map(row => {
        if (Array.isArray(row)) {
          return row.map(c => String(c ?? "").replace(/\s+/g, " ").trim()).join(" | ");
        }
        return String(row ?? "").replace(/\s+/g, " ").trim();
      }).filter(Boolean);
      if (lines.length) return lines.join("\n");
    }
    if (parsed && typeof parsed === "object") {
      return Object.entries(parsed)
        .map(([k, v]) => `${k}: ${String(v ?? "").replace(/\s+/g, " ").trim()}`)
        .join(" | ");
    }
  } catch (_) {
    // 非 JSON 時直接清理空白並回傳原字串
  }
  return String(rawJson).trim();
}

function normalizeBankTxForDashboard(tx) {
  const w = Number(tx.withdrawal || 0);
  const d = Number(tx.deposit || 0);
  const amount = d > 0 && w === 0 ? d : (w > 0 && d === 0 ? -w : d - w);
  const peerName = tx.resolved_counterparty_name || tx.counterparty_name || "";
  const showCode = shouldShowCounterpartyBankCode(tx.counterparty_account, tx.counterparty_bank_code);
  const bankPrefix = showCode ? `${tx.counterparty_bank_code} ` : "";
  const actualMerchant = String(tx.actual_merchant || "").trim();
  const actualBranch = String(tx.actual_branch || "").trim();
  let merchantMain = "";
  let branchSub = "";
  if (actualMerchant) {
    merchantMain = actualMerchant;
    branchSub = actualBranch;
  } else if (tx.counterparty_account) {
    merchantMain = `${bankPrefix}${tx.counterparty_account}`.trim();
    if (peerName) branchSub = peerName;
  } else if (tx.check_no) {
    merchantMain = String(tx.check_no);
    branchSub = "票號";
  } else if (tx.branch_code) {
    merchantMain = String(tx.branch_code);
    if (peerName) branchSub = peerName;
  } else if (tx.tx_seq) {
    merchantMain = String(tx.tx_seq);
  } else {
    merchantMain = tx.counterparty_bank_name || peerName || tx.summary || "—";
  }
  const memoParts = [];
  if (tx.remark) memoParts.push(String(tx.remark).trim());
  if (tx.memo) memoParts.push(String(tx.memo).trim());
  const feeVal = Number(tx.fee || 0);
  if (feeVal > 0) memoParts.push(`手續費 ${feeVal} 元`);
  const rawPipe = formatBankRawPipe(tx.raw_json);
  const accLabel = tx.account_alias || (tx.masked_no ? `存簿 ${tx.masked_no}` : "存簿帳戶");
  const dtStr = String(tx.tx_datetime || tx.tx_date || "");
  return {
    id: -Number(tx.id),
    bank_id: Number(tx.id),
    is_bank_tx: true,
    account_id: tx.account_id,
    institution_name: tx.institution_name || "中華郵政（郵局）",
    account_label: accLabel,
    actual_merchant: actualMerchant,
    actual_branch: actualBranch,
    counterparty_bank_code: tx.counterparty_bank_code || "",
    counterparty_account: tx.counterparty_account || "",
    check_no: tx.check_no || "",
    branch_code: tx.branch_code || "",
    tx_seq: tx.tx_seq || "",
    tx_datetime: dtStr,
    tx_type: tx.summary || "—",
    effective_tx_type: tx.summary || "—",
    category: tx.category || UNCATEGORIZED_LABEL || "尚未分類",
    effective_merchant: merchantMain,
    branch_name: branchSub,
    transit_operator: "",
    transit_route_station: memoParts.join(" · "),
    bus_route: "",
    boarding_stop: "",
    alighting_stop: "",
    amount,
    balance_after: tx.balance_after,
    is_internal_transfer: Boolean(tx.is_internal_transfer),
    is_merged_trip: false,
    is_edited: false,
    synced_at: tx.synced_at || tx.created_at || "",
    seq: tx.tx_seq || "",
    dedup_hash: tx.dedup_hash || "",
    raw_description: rawPipe,
    raw_snapshots: [
      {
        id: tx.id,
        seq: tx.tx_seq || "",
        dedup_hash: tx.dedup_hash || "",
        synced_at: tx.synced_at || tx.created_at || "",
        tx_datetime: dtStr,
        tx_type: tx.summary || "—",
        location: branchSub,
        merchant_name: merchantMain,
        raw_description: rawPipe,
        amount,
        balance_after: tx.balance_after,
      },
    ],
    edit_history: [],
    user_note: tx.user_note || "",
  };
}

function formatUniqueCode(tx) {
  const seq = tx.seq ? String(tx.seq).trim() : "";
  const idPart = `#${tx.id}`;
  const hashPart = tx.dedup_hash ? String(tx.dedup_hash).slice(0, 10) : "";
  if (seq && hashPart) return `<div class="mono cell-primary">${esc(idPart)} · ${esc(seq)}</div><div class="mono cell-sub">${esc(hashPart)}</div>`;
  if (hashPart) return `<div class="mono cell-primary">${esc(idPart)}</div><div class="mono cell-sub">${esc(hashPart)}</div>`;
  return `<div class="mono cell-primary">${esc(idPart)}</div>`;
}

function formatTripEndpoints(entryTime, exitTime) {
  const eFull = fmtTime(entryTime).trim();
  const xFull = fmtTime(exitTime).trim();
  const [eDate, eClock] = eFull.split(/\s+/);
  const [xDate, xClock] = xFull.split(/\s+/);
  if (eDate && xDate && eClock && xClock && eDate === xDate) {
    return { entry: eClock, exit: xClock };
  }
  return { entry: eFull, exit: xFull };
}

function formatTripPoint(station, timeText) {
  const st = station ? esc(station) : "";
  const tm = esc(timeText || "—");
  return st ? `${st} (${tm})` : `(${tm})`;
}

function updateUndoTripButton() {
  for (const id of ["undoTripBtn", "accUndoTripBtn"]) {
    const btn = document.getElementById(id);
    if (btn) btn.hidden = !(IS_EDITABLE && CAN_UNDO_TRIP);
  }
}

function showTripToast(message, showUndo = false) {
  const pairs = [
    ["tripToast", "tripToastText", "tripToastUndoBtn"],
    ["accTripToast", "accTripToastText", "accTripToastUndoBtn"],
  ];
  for (const [tId, txtId, btnId] of pairs) {
    const toast = document.getElementById(tId);
    const text = document.getElementById(txtId);
    const undoBtn = document.getElementById(btnId);
    if (!toast || !text || !undoBtn) continue;
    text.textContent = message;
    undoBtn.hidden = !(showUndo && IS_EDITABLE && CAN_UNDO_TRIP);
    toast.hidden = false;
  }
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    for (const [tId] of pairs) {
      const toast = document.getElementById(tId);
      if (toast) toast.hidden = true;
    }
  }, 8000);
}

function showRuleToast(message) {
  const el = document.getElementById("ruleToast");
  if (!el) return;
  el.textContent = message;
  el.hidden = false;
  if (ruleToastTimer) clearTimeout(ruleToastTimer);
  ruleToastTimer = setTimeout(() => {
    el.hidden = true;
  }, 5000);
}

function setRuleFormError(message) {
  const el = document.getElementById("ruleFormError");
  if (!el) return;
  if (!message) {
    el.hidden = true;
    el.textContent = "";
  } else {
    el.hidden = false;
    el.textContent = message;
  }
}

function getActiveRows(toggleId = "mergeTripsToggle") {
  const mergeToggle = document.getElementById(toggleId);
  const baseRows = mergeToggle && mergeToggle.checked ? MERGED_TX_DATA : RAW_TX_DATA;
  const bankRows = (BANK_DATA.transactions || []).map(normalizeBankTxForDashboard);
  if (!bankRows.length) return baseRows;
  return baseRows.concat(bankRows).sort((a, b) => {
    const ta = String(a.tx_datetime || "");
    const tb = String(b.tx_datetime || "");
    if (ta !== tb) return tb.localeCompare(ta);
    return Number(b.id) - Number(a.id);
  });
}

function detectTxMode(tx) {
  const op = String(tx.transit_operator || tx.raw_operator || "");
  if (tx.youbike_station_code || /YouBike/i.test(op)) return "youbike";
  if (/客運|公車|巨業交通/.test(op)) return "bus";
  if (/台灣鐵路|臺灣鐵路|台鐵|臺鐵|高鐵|捷運|輕軌/.test(op)) return "rail";
  return "general";
}

function rowMatchesQuery(tx, q) {
  if (!q) return true;
  const text = [
    tx.institution_name,
    tx.account_label,
    tx.effective_tx_type,
    tx.tx_type,
    tx.effective_merchant,
    tx.transit_operator,
    tx.transit_route_station,
    tx.bus_route,
    tx.boarding_stop,
    tx.alighting_stop,
    tx.branch_name,
    tx.location,
    tx.raw_description,
    tx.provider,
  ].join(" ").toLowerCase();
  return text.includes(q);
}

function setTxViewTab(tab) {
  TX_VIEW_TAB = tab || "all";
  document.querySelectorAll("[data-tx-tab]").forEach(btn => {
    btn.classList.toggle("active", btn.getAttribute("data-tx-tab") === TX_VIEW_TAB);
  });
  renderRows();
}

function getFiltered() {
  const q = (document.getElementById("searchInput")?.value || "").trim().toLowerCase();
  const inst = document.getElementById("instFilter")?.value || "";
  const accId = document.getElementById("accountFilter")?.value || "";
  const cat = document.getElementById("categoryFilter")?.value || "";
  const dir = document.getElementById("directionFilter")?.value || "";
  const dateFrom = document.getElementById("dateFromFilter")?.value || "";
  const dateTo = document.getElementById("dateToFilter")?.value || "";

  return getActiveRows("mergeTripsToggle").filter(tx => {
    const amt = Number(tx.amount || 0);
    if (TX_VIEW_TAB === "income" && amt <= 0) return false;
    if (TX_VIEW_TAB === "expense" && amt >= 0) return false;
    if (TX_VIEW_TAB === "zero" && amt !== 0) return false;

    if (inst && tx.institution_name !== inst) return false;
    if (accId && String(tx.account_id) !== String(accId)) return false;
    if (cat && tx.category !== cat) return false;
    if (dir === "expense" && (tx.is_internal_transfer || amt >= 0)) return false;
    if (dir === "income" && (tx.is_internal_transfer || amt <= 0)) return false;
    if (dir === "zero" && amt !== 0) return false;
    if (dir === "transfer" && !tx.is_internal_transfer) return false;
    const txDate = String(tx.tx_datetime || "").slice(0, 10);
    if (dateFrom && txDate < dateFrom) return false;
    if (dateTo && txDate > dateTo) return false;
    return rowMatchesQuery(tx, q);
  });
}

function getAccountDetailRows() {
  const q = (document.getElementById("accSearchInput")?.value || "").trim().toLowerCase();
  const cat = document.getElementById("accCategoryFilter")?.value || "";
  return getActiveRows("accMergeTripsToggle").filter(tx => {
    if (SELECTED_ACCOUNT_ID !== null && Number(tx.account_id) !== SELECTED_ACCOUNT_ID) return false;
    if (cat && tx.category !== cat) return false;
    return rowMatchesQuery(tx, q);
  });
}

function findTxById(txId, sourceRows) {
  const list = sourceRows || getActiveRows("mergeTripsToggle");
  const found = list.find(t => Number(t.id) === Number(txId));
  if (found) return found;
  const rawFound = RAW_TX_DATA.find(t => Number(t.id) === Number(txId));
  if (rawFound) return rawFound;
  if (Number(txId) < 0) {
    const bankMatch = (BANK_DATA.transactions || []).find(t => Number(t.id) === -Number(txId));
    if (bankMatch) return normalizeBankTxForDashboard(bankMatch);
  }
  return null;
}

function updateLinkBanner() {
  for (const [bId, txtId] of [["linkBanner", "linkBannerText"], ["accLinkBanner", "accLinkBannerText"]]) {
    const banner = document.getElementById(bId);
    const text = document.getElementById(txtId);
    if (!banner || !text) continue;
    if (!pendingLinkTx) {
      banner.hidden = true;
      text.textContent = "";
    } else {
      banner.hidden = false;
      text.textContent = `已選取起點：#${pendingLinkTx.id} ${fmtTime(pendingLinkTx.tx_datetime)}（${pendingLinkTx.transit_operator || pendingLinkTx.effective_merchant}）— 請點選另一筆交易的「連至此」以合併行程。`;
    }
  }
}

function cancelLinkSelection() {
  pendingLinkTx = null;
  updateLinkBanner();
  renderCurrentView();
}

async function handleLinkClickById(txId) {
  const tx = findTxById(txId, ACTIVE_PAGE === "account_detail" ? getAccountDetailRows() : getFiltered());
  if (!tx) return;
  if (!IS_EDITABLE) {
    alert("目前為離線檢視模式；若要連結或解除行程，請執行 py -3.14 -m web.dashboard_server。");
    return;
  }
  if (tx.is_merged_trip) {
    alert("請先解除已合併的行程，再重新連結。");
    return;
  }
  if (!pendingLinkTx) {
    pendingLinkTx = tx;
    updateLinkBanner();
    renderCurrentView();
    return;
  }
  if (Number(pendingLinkTx.id) === Number(tx.id)) {
    cancelLinkSelection();
    return;
  }
  try {
    const resp = await fetch("/api/trips/link", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ entry_tx_id: pendingLinkTx.id, exit_tx_id: tx.id }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      alert(res.error || "連結失敗。");
      return;
    }
    applyDashboardData(res.data);
    cancelLinkSelection();
    showTripToast("已手動連結行程。", true);
  } catch (err) {
    alert(`連線失敗：${err}`);
  }
}

async function handleUnlinkClickById(txId) {
  const tx = findTxById(txId, ACTIVE_PAGE === "account_detail" ? getAccountDetailRows() : getFiltered());
  if (!tx || !tx.is_merged_trip || !tx.trip_info) return;
  if (!IS_EDITABLE) {
    alert("目前為離線檢視模式；若要解除行程，請執行 py -3.14 -m web.dashboard_server。");
    return;
  }
  try {
    const resp = await fetch("/api/trips/unlink", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({
        entry_tx_id: tx.trip_info.entry_tx_id,
        exit_tx_id: tx.trip_info.exit_tx_id,
      }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      alert(res.error || "解除行程失敗。");
      return;
    }
    applyDashboardData(res.data);
    renderCurrentView();
    showTripToast("已解除行程連結。", true);
  } catch (err) {
    alert(`連線失敗：${err}`);
  }
}

async function handleUndoTrip() {
  if (!IS_EDITABLE) return;
  try {
    const resp = await fetch("/api/trips/undo", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({}),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      alert(res.error || "復原失敗。");
      return;
    }
    applyDashboardData(res.data);
    renderCurrentView();
    const label = res.result && res.result.action_type === "unlink_block"
      ? "已復原上一次解除行程操作。"
      : "已復原上一次連結行程操作。";
    showTripToast(label, false);
  } catch (err) {
    alert(`連線失敗：${err}`);
  }
}

function applyDashboardData(data) {
  __DASH_DATA__ = data;
  ACCOUNTS_DATA = data.accounts || ACCOUNTS_DATA;
  RAW_TX_DATA = data.transactions || [];
  MERGED_TX_DATA = data.merged_transactions || RAW_TX_DATA;
  ALL_CATEGORIES = data.all_categories || ALL_CATEGORIES;
  if (Array.isArray(data.builtin_rules)) BUILTIN_RULES = data.builtin_rules;
  if (Array.isArray(data.custom_rules)) CUSTOM_RULES = data.custom_rules;
  if (data.securities && typeof data.securities === "object") SECURITIES_DATA = data.securities;
  CAN_UNDO_TRIP = Boolean(data.can_undo_trip_link);
  LAST_TRIP_ACTION = data.last_trip_action || null;
  updateUndoTripButton();
  populateFilterOptions();
  populateCustomRuleCategories();
}

function rowMatchesLastTripAction(tx) {
  if (!IS_EDITABLE || !CAN_UNDO_TRIP || !LAST_TRIP_ACTION) return false;
  const targetIds = new Set([
    Number(LAST_TRIP_ACTION.entry_tx_id),
    Number(LAST_TRIP_ACTION.exit_tx_id),
  ]);
  const rawIds = Array.isArray(tx.merged_raw_ids) ? tx.merged_raw_ids : [tx.id];
  return rawIds.some(id => targetIds.has(Number(id)));
}

function buildTxRowHtml(tx, options = {}) {
  const showInst = options.showInst !== false;
  const showAccount = options.showAccount !== false;
  const showBalance = Boolean(options.showBalance);
  const amtNum = Number(tx.amount);
  const isInternal = Boolean(tx.is_internal_transfer);
  const amtClass = isInternal ? "muted" : (amtNum < 0 ? "expense-text" : (amtNum > 0 ? "income-text" : "muted"));
  const catBadge = tx.category === UNCATEGORIZED_LABEL ? "warn" : (isInternal ? "neutral" : "info");

  const storeCell = tx.transit_operator
    ? `<div class="cell-primary">${esc(tx.transit_operator)}</div>${tx.bus_route ? `<div class="cell-sub">${esc(tx.bus_route)}</div>` : ""}`
    : `<div class="cell-primary">${esc(tx.effective_merchant || "—")}</div>`;

  const instName = String(tx.institution_name || "");
  const opName = String(tx.transit_operator || "");
  const isBusOp = /客運|公車|巨業交通/.test(opName);
  const isYouBike = Boolean(tx.youbike_station_code) || /YouBike/i.test(opName);
  const isTra = /台鐵|臺鐵|台灣鐵路|臺灣鐵路/.test(opName);
  let routeLabel = "";
  if (tx.transit_route_station) {
    if (isYouBike) {
      routeLabel = "";
    } else if (isTra && !(tx.boarding_stop || tx.alighting_stop) && /EasyCard|悠遊卡/i.test(instName)) {
      routeLabel = "出站站點";
    } else if (isBusOp && /iPASS|一卡通/i.test(instName) && !(tx.boarding_stop || tx.alighting_stop)) {
      routeLabel = "站序";
    } else if (isBusOp && /(icash|愛金卡|EasyCard|悠遊卡)/i.test(instName) && !(tx.boarding_stop || tx.alighting_stop)) {
      routeLabel = "路線";
    }
  }
  const routeCell = tx.transit_route_station
    ? `<div>${esc(tx.transit_route_station)}</div>${routeLabel ? `<div class="cell-sub">${routeLabel}</div>` : ""}`
    : "—";

  const typeCell = tx.is_merged_trip
    ? `<span class="badge trip">${esc(tx.effective_tx_type || tx.tx_type || "—")}</span>`
    : `${esc(tx.effective_tx_type || tx.tx_type || "—")}`;
  const editedFlag = "";
  const internalFlag = isInternal ? ' <span class="badge neutral">互轉</span>' : "";
  const isSelectedForLink = pendingLinkTx && Number(pendingLinkTx.id) === Number(tx.id);
  const rowClass = [
    "clickable-row",
    isInternal ? "internal-transfer-row" : "",
    tx.is_merged_trip && tx.trip_info ? "has-trip-detail" : "",
    isSelectedForLink ? "link-selected-row" : "",
  ].filter(Boolean).join(" ");

  let linkBtnHtml = "";
  if (tx.is_merged_trip) {
    linkBtnHtml = `<button type="button" class="mini-btn warn-btn" onclick="event.stopPropagation(); handleUnlinkClickById(${tx.id})">解除</button>`;
  } else if (isSelectedForLink) {
    linkBtnHtml = `<button type="button" class="mini-btn" onclick="event.stopPropagation(); cancelLinkSelection()">取消</button>`;
  } else {
    const btnText = pendingLinkTx ? "連至此" : "連結";
    const btnCls = pendingLinkTx ? "mini-btn link-target-btn" : "mini-btn";
    linkBtnHtml = `<button type="button" class="${btnCls}" onclick="event.stopPropagation(); handleLinkClickById(${tx.id})">${btnText}</button>`;
  }

  const undoBtnHtml = rowMatchesLastTripAction(tx)
    ? `<button type="button" class="mini-btn undo-inline-btn" onclick="event.stopPropagation(); handleUndoTrip()">復原</button>`
    : "";

  const totalCols = 7 + (showInst ? 1 : 0) + (showAccount ? 1 : 0) + (showBalance ? 1 : 0);
  const leftSpan = 3 + (showInst ? 1 : 0) + (showAccount ? 1 : 0);
  const rightSpan = totalCols - leftSpan;

  let htmlRow = `<tr class="${rowClass}" onclick="openDetailModalById(${tx.id})">
    <td class="muted nowrap">${esc(fmtTime(tx.tx_datetime))}</td>
    ${showInst ? `<td class="nowrap">${esc(tx.institution_name || "—")}</td>` : ""}
    ${showAccount ? `<td class="nowrap">${esc(tx.account_label || "—")}</td>` : ""}
    <td class="nowrap"><span class="badge ${catBadge}">${esc(tx.category)}</span>${internalFlag}</td>
    <td class="nowrap">${typeCell}${editedFlag}</td>
    <td>${storeCell}</td>
    <td>${routeCell}</td>
    <td class="right nowrap ${amtClass}">${fmtMoney(tx.amount, true)}</td>
    ${showBalance ? `<td class="right nowrap muted">${fmtMoney(tx.balance_after, false)}</td>` : ""}
    <td class="center nowrap" onclick="event.stopPropagation()">
      <button type="button" class="mini-btn" onclick="openDetailModalById(${tx.id})">明細</button>
      <button type="button" class="mini-btn" onclick="openEditModalById(${tx.id})">編輯</button>
      ${linkBtnHtml}
      ${undoBtnHtml}
      <button type="button" class="mini-btn" onclick="openRawModalById(${tx.id})">原始</button>
    </td>
  </tr>`;

  if (tx.is_merged_trip && tx.trip_info) {
    const ti = tx.trip_info;
    const times = formatTripEndpoints(ti.entry_time, ti.exit_time);
    const entryText = formatTripPoint(ti.entry_station, times.entry);
    const exitText = formatTripPoint(ti.exit_station, times.exit);
    const tagText = ti.is_manual_link ? "手動連結" : "自動合併";
    htmlRow += `<tr class="trip-detail-row ${isInternal ? "internal-transfer-row" : ""}">
      <td colspan="${leftSpan}"></td>
      <td colspan="${rightSpan}" class="trip-detail-cell">
        ↳ <span class="badge trip-mini">${tagText}</span> 進站 <strong>${entryText}</strong> → 出站 <strong>${exitText}</strong> · 旅程 <strong>${esc(ti.duration_text)}</strong>
      </td>
    </tr>`;
  }
  return htmlRow;
}

function hoverTxPair(txId, active) {
  const rows = document.querySelectorAll(`tr[data-tx-pair="${txId}"]`);
  rows.forEach(r => r.classList.toggle("is-pair-hover", Boolean(active)));
}

function stripTransitListTags(text, opts = {}) {
  let s = String(text || "").trim();
  if (!s) return "";
  s = s.replace(/\((?:路線|站序|出站)\)/g, "").replace(/^路線:\s*/g, "").trim();
  if (opts.isYouBike && opts.hasYouBikeCode) {
    const stripped = s.replace(/\s*\([A-Za-z0-9]{3,6}\)\s*/g, " ").replace(/\s+/g, " ").trim();
    if (stripped) s = stripped;
  }
  return s;
}

function buildTxTwoRowEHtml(tx) {
  const amtNum = Number(tx.amount);
  const isInternal = Boolean(tx.is_internal_transfer);
  const amtClass = amtNum < 0 ? "expense-text" : (amtNum > 0 ? "income-text" : "muted");
  const catBadge = tx.category === UNCATEGORIZED_LABEL ? "warn" : "info";
  const instName = String(tx.institution_name || "—");
  const instKey = getInstColorKey(instName);

  const partyMain = tx.transit_operator || tx.effective_merchant || "—";
  const opName = String(tx.transit_operator || "");
  const isYouBike = Boolean(tx.youbike_station_code) || /YouBike/i.test(opName);

  // 交易對象小灰字：戶名／分店／路線／站點（不含 (路線)、路線:、(站序)、(出站)、已解析之 YouBike 短碼，並去除重複文字）
  const partySubLines = [];
  const seenPartySubs = new Set();
  const pushPartySub = (text, isEscaped = false) => {
    const raw = String(text || "").trim();
    if (!raw || raw === partyMain || seenPartySubs.has(raw)) return;
    seenPartySubs.add(raw);
    partySubLines.push(isEscaped ? raw : esc(raw));
  };
  if (tx.branch_name) {
    pushPartySub(tx.branch_name);
  }
  if (!tx.is_bank_tx) {
    if (tx.bus_route) {
      pushPartySub(stripTransitListTags(tx.bus_route));
    }
    if (tx.is_merged_trip && tx.trip_info) {
      const ti = tx.trip_info;
      const times = formatTripEndpoints(ti.entry_time, ti.exit_time);
      const eSt = stripTransitListTags(ti.entry_station, { isYouBike, hasYouBikeCode: Boolean(tx.youbike_station_code) });
      const xSt = stripTransitListTags(ti.exit_station, { isYouBike, hasYouBikeCode: Boolean(tx.youbike_station_code) });
      const eTm = String(times.entry || "").slice(0, 5);
      const xTm = String(times.exit || "").slice(0, 5);
      const dur = String(ti.duration_text || "").trim();
      let tripTxt = (eSt && xSt && eSt === xSt)
        ? `${esc(eSt)}(${esc(eTm)}→${esc(xTm)})`
        : `${esc(eSt)}(${esc(eTm)}) → ${esc(xSt)}(${esc(xTm)})`;
      if (dur) tripTxt += ` · ${esc(dur)}`;
      pushPartySub(tripTxt, true);
    } else if (tx.transit_route_station) {
      const cleanRoute = stripTransitListTags(tx.transit_route_station, {
        isYouBike,
        hasYouBikeCode: Boolean(tx.youbike_station_code),
      });
      if (cleanRoute) pushPartySub(cleanRoute);
    }
  }
  const partySub = partySubLines.length
    ? partySubLines.map(line => `<div class="cell-sub">${line}</div>`).join("")
    : "";

  // 備註／附言：大黑字為原有備註（無原有備註且無使用者備註時才顯示 —），小灰字為可自行登打之使用者備註
  const origMemo = tx.is_bank_tx ? String(tx.transit_route_station || "").trim() : "";
  const noteEditAction = tx.is_bank_tx
    ? `openBankTxEditModal(${tx.bank_id})`
    : `openEditModalById(${tx.id})`;
  const noteHtml = tx.user_note
    ? `<div class="cell-sub" title="點擊編輯備註" onclick="event.stopPropagation(); ${noteEditAction}">${esc(tx.user_note)}</div>`
    : "";
  const origMemoHtml = origMemo
    ? `<div class="cell-primary">${esc(origMemo)}</div>`
    : (noteHtml ? "" : '<div class="cell-primary">—</div>');
  const memoHtml = `${origMemoHtml}${noteHtml}`;

  const typeCell = tx.is_merged_trip
    ? `<span class="badge trip">${esc(tx.effective_tx_type || tx.tx_type || "—")}</span>`
    : `${esc(tx.effective_tx_type || tx.tx_type || "—")}`;
  const editedFlag = "";
  const internalFlag = isInternal ? ' <span class="badge neutral">互轉</span>' : "";
  const isSelectedForLink = pendingLinkTx && Number(pendingLinkTx.id) === Number(tx.id);
  const stateCls = isSelectedForLink ? "link-selected-row" : "";

  let linkBtnHtml = "";
  if (tx.is_merged_trip) {
    linkBtnHtml = `<button type="button" class="mini-btn warn-btn" onclick="event.stopPropagation(); handleUnlinkClickById(${tx.id})">解除</button>`;
  } else if (isSelectedForLink) {
    linkBtnHtml = `<button type="button" class="mini-btn" onclick="event.stopPropagation(); cancelLinkSelection()">取消</button>`;
  } else {
    const btnText = pendingLinkTx ? "連至此" : "連結";
    const btnCls = pendingLinkTx ? "mini-btn link-target-btn" : "mini-btn";
    linkBtnHtml = `<button type="button" class="${btnCls}" onclick="event.stopPropagation(); handleLinkClickById(${tx.id})">${btnText}</button>`;
  }
  const undoBtnHtml = rowMatchesLastTripAction(tx)
    ? `<button type="button" class="mini-btn undo-inline-btn" onclick="event.stopPropagation(); handleUndoTrip()">復原</button>`
    : "";

  const balText = tx.balance_after !== null && tx.balance_after !== undefined && tx.balance_after !== ""
    ? `結存 ${fmtMoney(tx.balance_after, false)}`
    : "—";

  let partyHtml = `<div class="cell-primary">${esc(partyMain)}</div>`;
  if (tx.is_bank_tx && !tx.actual_merchant) {
    if (tx.counterparty_account) {
      const bankPrefix = shouldShowCounterpartyBankCode(tx.counterparty_account, tx.counterparty_bank_code)
        ? `<span class="muted" style="margin-right:4px;">${esc(tx.counterparty_bank_code)}</span>`
        : "";
      partyHtml = `<div class="cell-primary acct-mono">${bankPrefix}${formatBankAccountHtml(tx.counterparty_account, tx.counterparty_bank_code)}</div>`;
    } else if (tx.check_no || tx.branch_code || tx.tx_seq) {
      partyHtml = `<div class="cell-primary acct-mono">${esc(partyMain)}</div>`;
    }
  }

  return `<tr class="tx-e-r1 ${stateCls}" data-tx-pair="${tx.id}" onmouseenter="hoverTxPair(${tx.id}, true)" onmouseleave="hoverTxPair(${tx.id}, false)" onclick="openDetailModalById(${tx.id})">
      <td class="tx-e-time mono muted">${esc(fmtTimeWithWeekday(tx.tx_datetime))}</td>
      <td class="tx-e-cat nowrap" rowspan="2"><span class="badge ${catBadge}">${esc(tx.category)}</span>${internalFlag}</td>
      <td class="nowrap">${typeCell}${editedFlag}</td>
      <td>${partyHtml}${partySub}</td>
      <td>${memoHtml}</td>
      <td class="right nowrap ${amtClass}">${fmtMoney(tx.amount, true)}</td>
    </tr>
    <tr class="tx-e-r2 ${stateCls}" data-tx-pair="${tx.id}" onmouseenter="hoverTxPair(${tx.id}, true)" onmouseleave="hoverTxPair(${tx.id}, false)" onclick="openDetailModalById(${tx.id})">
      <td></td>
      <td colspan="3">
        <div class="tx-e-r2-mid">
          <div class="tx-e-r2-left">
            <span class="inst-invert-badge ${instKey}" title="${esc(instName)}">${esc(getShortInstitutionName(instName))}</span>
            <strong>${esc(tx.account_label || "—")}</strong>
          </div>
          <div class="tx-e-ops" onclick="event.stopPropagation()">
            <button type="button" class="mini-btn" onclick="openDetailModalById(${tx.id})">明細</button>
            ${tx.is_bank_tx
              ? `<button type="button" class="mini-btn" onclick="openBankTxEditModal(${tx.bank_id})">編輯</button>`
              : `<button type="button" class="mini-btn" onclick="openEditModalById(${tx.id})">編輯</button>${linkBtnHtml}${undoBtnHtml}`}
          </div>
        </div>
      </td>
      <td class="right tx-e-bal">${esc(balText)}</td>
    </tr>`;
}

function toggleCategoryChipFilter(cat) {
  const sel = document.getElementById("categoryFilter");
  if (!sel) return;
  sel.value = sel.value === cat ? "" : cat;
  renderRows();
}

function renderCategoryTotals(rows) {
  const bar = document.getElementById("txCategoryTotals");
  if (!bar) return;
  if (!rows.length) {
    bar.innerHTML = '<span class="muted" style="font-size:12.5px;">目前條件無分類統計資料</span>';
    return;
  }
  const map = new Map();
  for (const r of rows) {
    const cat = r.category || UNCATEGORIZED_LABEL || "未分類";
    const cur = map.get(cat) || { category: cat, count: 0, total: 0, internalCount: 0 };
    cur.count += 1;
    if (r.is_internal_transfer) cur.internalCount += 1;
    else cur.total += Number(r.amount || 0);
    map.set(cat, cur);
  }
  const items = Array.from(map.values()).sort((a, b) => Math.abs(b.total) - Math.abs(a.total) || b.count - a.count);
  const activeCat = document.getElementById("categoryFilter")?.value || "";
  bar.innerHTML = items.map(it => {
    const activeCls = activeCat === it.category ? "active" : "";
    const amtText = it.total === 0 ? "NT$ 0" : fmtMoney(it.total, true);
    const amtCls = it.total < 0 ? "expense-text" : (it.total > 0 ? "income-text" : "muted");
    const extra = it.internalCount > 0 ? ` <span class="muted">(含互轉 ${it.internalCount})</span>` : "";
    const safeCat = esc(it.category);
    const jsCat = JSON.stringify(it.category);
    return `<button type="button" class="cat-total-chip ${activeCls}" onclick='toggleCategoryChipFilter(${jsCat})'>
      <span>${safeCat}</span>
      <span class="cat-count">${it.count}筆</span>
      <strong class="${amtCls}">${amtText}</strong>${extra}
    </button>`;
  }).join("");
}

function renderRows() {
  const body = document.getElementById("txBody");
  if (!body) return;
  const rows = getFiltered();

  const bar = document.getElementById("txSummaryBar");
  if (bar) {
    let exp = 0;
    let inc = 0;
    let zeroCount = 0;
    let internalCount = 0;
    for (const r of rows) {
      const n = Number(r.amount || 0);
      if (r.is_internal_transfer) {
        internalCount += 1;
        continue;
      }
      if (n < 0) exp += Math.abs(n);
      else if (n > 0) inc += n;
      else zeroCount += 1;
    }
    const chips = [
      `<span class="summary-chip">共 ${rows.length} 筆</span>`,
      `<span class="summary-chip expense-text">支出 -NT$ ${exp.toLocaleString("zh-TW")}</span>`,
      `<span class="summary-chip income-text">收入／加值 +NT$ ${inc.toLocaleString("zh-TW")}</span>`,
    ];
    if (zeroCount > 0) chips.push(`<span class="summary-chip muted">零值 ${zeroCount} 筆</span>`);
    if (internalCount > 0) chips.push(`<span class="summary-chip muted">互轉 ${internalCount} 筆</span>`);
    bar.innerHTML = chips.join("");
  }

  renderCategoryTotals(rows);

  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty-row">沒有符合條件的交易明細</td></tr>';
    return;
  }
  body.innerHTML = rows.map(tx => buildTxTwoRowEHtml(tx)).join("");
}

function openDetailModalById(txId) {
  const tx = findTxById(txId, ACTIVE_PAGE === "account_detail" ? getAccountDetailRows() : getFiltered());
  if (!tx) return;
  if (tx.is_bank_tx) {
    openBankTxDetailModal(tx.bank_id);
    return;
  }
  const modal = document.getElementById("detailModal");
  const title = document.getElementById("detailModalTitle");
  const body = document.getElementById("detailModalBody");
  if (!modal || !body) return;

  if (title) title.textContent = `單筆交易明細 #${tx.id}`;
  const amtNum = Number(tx.amount || 0);
  const amtCls = tx.is_internal_transfer ? "muted" : (amtNum < 0 ? "expense-text" : (amtNum > 0 ? "income-text" : "muted"));
  const fields = [
    ["交易時間", fmtTime(tx.tx_datetime)],
    ["金額", `<span class="${amtCls}">${fmtMoney(tx.amount, true)}</span>`],
    ["來源機構", esc(tx.institution_name || "—")],
    ["帳戶別", esc(tx.account_label || "—")],
    ["分類", `<span class="badge ${tx.category === UNCATEGORIZED_LABEL ? "warn" : "info"}">${esc(tx.category || "—")}</span>`],
    ["內部互轉", tx.is_internal_transfer ? "是（計入淺灰顯示，不納入一般收支合計）" : "否"],
    ["交易類別", esc(tx.effective_tx_type || tx.tx_type || "—")],
    ["商店／業者", esc(tx.transit_operator || tx.effective_merchant || "—")],
    ["公車路線", esc(tx.bus_route || "—")],
    ["路線／站點", esc(tx.transit_route_station || "—")],
    ["上／進站", esc(tx.boarding_stop || "—")],
    ["下／出站", esc(tx.alighting_stop || "—")],
    ["同步時間", esc(fmtTime(tx.synced_at || tx.created_at || "—"))],
    ["唯一代碼 / 序號", `<span class="mono">${esc(tx.seq ? `#${tx.id} · ${tx.seq}` : `#${tx.id}`)}${tx.dedup_hash ? ` · ${esc(String(tx.dedup_hash).slice(0, 16))}` : ""}</span>`],
  ];

  let html = `<div class="detail-grid">${fields.map(([k, v]) =>
    `<div class="detail-item"><span class="field-label">${esc(k)}</span><div class="detail-val">${v}</div></div>`
  ).join("")}</div>`;

  if (tx.is_merged_trip && tx.trip_info) {
    const ti = tx.trip_info;
    const times = formatTripEndpoints(ti.entry_time, ti.exit_time);
    html += `<div class="alert info" style="margin-top:12px;"><strong>${ti.is_manual_link ? "手動連結行程" : "自動合併行程"}</strong>：進站 ${formatTripPoint(ti.entry_station, times.entry)} → 出站 ${formatTripPoint(ti.exit_station, times.exit)} · 旅程 <strong>${esc(ti.duration_text)}</strong></div>`;
  }

  const snaps = tx.raw_snapshots || [];
  html += `<div style="margin-top:14px;">
    <div style="font-weight:600; font-size:13px; margin-bottom:6px; color:#334155;">原始同步資料</div>
    ${snaps.length
      ? `<table class="sub-table">
          <thead><tr><th>唯一代碼 / 序號</th><th>同步時間</th><th>原始時間</th><th>原始摘要</th></tr></thead>
          <tbody>
            ${snaps.map(s => `<tr>
              <td class="nowrap">${formatUniqueCode(s)}</td>
              <td class="muted nowrap">${esc(fmtTime(s.synced_at || s.created_at || "—"))}</td>
              <td class="nowrap">${esc(fmtTime(s.tx_datetime))}</td>
              <td class="mono">${esc(s.raw_description || "—")}</td>
            </tr>`).join("")}
          </tbody>
        </table>`
      : `<div class="readonly-box"><div class="readonly-text mono">${esc(tx.raw_description || "—")}</div></div>`}
  </div>`;

  body.innerHTML = html;

  const editBtn = document.getElementById("detailOpenEditBtn");
  const rawBtn = document.getElementById("detailOpenRawBtn");
  if (editBtn) editBtn.onclick = () => { closeDetailModal(); openEditModalById(tx.id); };
  if (rawBtn) rawBtn.hidden = true;

  modal.hidden = false;
}

function closeDetailModal() {
  const modal = document.getElementById("detailModal");
  if (modal) modal.hidden = true;
}

let ACCOUNT_SORT_MODE = false;
let accountCopyToastTimer = null;

function showAccountCopyToast(message) {
  const el = document.getElementById("accountCopyToast");
  const txt = document.getElementById("accountCopyToastText");
  if (!el || !txt) return;
  txt.textContent = message;
  el.hidden = false;
  if (accountCopyToastTimer) clearTimeout(accountCopyToastTimer);
  accountCopyToastTimer = setTimeout(() => { el.hidden = true; }, 4500);
}

function toggleAccountSortMode() {
  ACCOUNT_SORT_MODE = !ACCOUNT_SORT_MODE;
  const btn = document.getElementById("toggleAccountSortBtn");
  if (btn) {
    btn.textContent = ACCOUNT_SORT_MODE ? "完成排序" : "調整排序";
    btn.classList.toggle("primary", ACCOUNT_SORT_MODE);
  }
  renderAccountsCards("accountsGrid", { grouped: true });
}

async function copyAccountFullNo(ev, accId) {
  ev.preventDefault();
  ev.stopPropagation();
  if (!IS_EDITABLE) {
    alert("請以 py -3.14 -m web.dashboard_server 啟動後再複製完整帳號／卡號。");
    return;
  }
  try {
    const resp = await fetch("/api/accounts/copy-number", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ account_id: Number(accId) }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok || !res.full_number) {
      showAccountCopyToast(res.error || "無法取得完整卡號／帳號。");
      return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(res.full_number);
    } else {
      const ta = document.createElement("textarea");
      ta.value = res.full_number;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    showAccountCopyToast("已複製完整卡號／帳號至剪貼簿。");
  } catch (err) {
    showAccountCopyToast(`複製失敗：${err}`);
  }
}

async function moveAccountOrder(ev, accId, delta) {
  ev.preventDefault();
  ev.stopPropagation();
  const target = ACCOUNTS_DATA.find(a => Number(a.id) === Number(accId));
  if (!target) return;
  const group = target.institution_group || "銀行";
  const sameInst = ACCOUNTS_DATA.filter(
    a => (a.institution_group || "銀行") === group && (a.institution_name || "") === (target.institution_name || "")
  );
  const idx = sameInst.findIndex(a => Number(a.id) === Number(accId));
  const swapIdx = idx + delta;
  if (idx < 0 || swapIdx < 0 || swapIdx >= sameInst.length) return;
  const tmp = sameInst[idx];
  sameInst[idx] = sameInst[swapIdx];
  sameInst[swapIdx] = tmp;

  const newInstIds = sameInst.map(a => Number(a.id));
  let ptr = 0;
  const orderedIds = ACCOUNTS_DATA.map(a => {
    if ((a.institution_group || "銀行") === group && (a.institution_name || "") === (target.institution_name || "")) {
      return newInstIds[ptr++];
    }
    return Number(a.id);
  });

  if (!IS_EDITABLE) {
    alert("請改以 py -3.14 -m web.dashboard_server 開啟後再儲存排序。");
    return;
  }
  try {
    const resp = await fetch("/api/accounts/reorder", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ ordered_ids: orderedIds }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      showAccountCopyToast(res.error || "儲存排序失敗。");
      return;
    }
    if (res.data) applyDashboardData(res.data);
    renderAccountsCards("accountsGrid", { grouped: true });
    renderAccountsCards("overviewAccountsGrid", { grouped: false });
  } catch (err) {
    showAccountCopyToast(`儲存排序失敗：${err}`);
  }
}

function buildAccountCardHtml(acc, options = {}) {
  const showSort = Boolean(options.showSort);
  const href = IS_FILE_PROTOCOL ? `#account/${acc.id}` : `/accounts/${acc.id}`;
  const clickAttr = IS_FILE_PROTOCOL ? `onclick="event.preventDefault(); navigateOffline('account_detail', ${acc.id});"` : "";
  const instName = acc.institution_name || "";
  const cardName = acc.card_display_name || acc.account_label || acc.alias || "未命名帳戶";
  const maskedText = acc.display_masked_no || acc.masked_no || "—";
  const syncText = acc.last_synced_at ? fmtTime(acc.last_synced_at).slice(0, 16) : "尚未同步";
  const sortHtml = showSort
    ? `<div class="account-sort-controls" onclick="event.preventDefault(); event.stopPropagation();">
         <span class="muted" style="font-size:11px; margin-right:auto;">同公司排序</span>
         <button type="button" class="mini-btn" onclick="moveAccountOrder(event, ${acc.id}, -1)">↑</button>
         <button type="button" class="mini-btn" onclick="moveAccountOrder(event, ${acc.id}, 1)">↓</button>
       </div>`
    : "";

  return `<a class="account-card" href="${href}" ${clickAttr}>
    <div class="account-card-top">
      <div>
        <div class="account-inst">${esc(instName)}</div>
        <div class="account-name">${esc(cardName)}</div>
      </div>
      <span class="badge neutral">${esc(acc.currency || "TWD")}</span>
    </div>
    <div class="account-mask-row">
      <span class="account-mask mono">${esc(maskedText)}</span>
      <button type="button" class="copy-mini-btn" onclick="copyAccountFullNo(event, ${acc.id})">複製</button>
    </div>
    <div class="account-bal">${fmtMoney(acc.last_balance, false)}</div>
    <div class="account-foot">
      <span class="account-sync-line">最後同步：${esc(syncText)}</span>
    </div>
    ${sortHtml}
  </a>`;
}

function renderAccountsCards(containerId, options = {}) {
  const container = document.getElementById(containerId);
  if (!container) return;
  if (!ACCOUNTS_DATA.length) {
    container.innerHTML = '<div class="empty-row">尚無已匯入的帳戶</div>';
    return;
  }
  const grouped = Boolean(options.grouped);
  if (!grouped) {
    container.innerHTML = ACCOUNTS_DATA.map(acc => buildAccountCardHtml(acc, { showSort: false })).join("");
    return;
  }

  const groupOrder = ["銀行", "證券", "電子票證"];
  const groups = new Map(groupOrder.map(g => [g, []]));
  for (const acc of ACCOUNTS_DATA) {
    const g = acc.institution_group || "銀行";
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(acc);
  }

  let html = "";
  for (const [gName, items] of groups.entries()) {
    if (!items.length) continue;
    const instGroups = new Map();
    for (const acc of items) {
      const instKey = String(acc.institution_code || acc.institution_name || "other");
      const instName = String(acc.institution_name || acc.institution_code || "其他機構");
      if (!instGroups.has(instKey)) instGroups.set(instKey, { name: instName, items: [] });
      instGroups.get(instKey).items.push(acc);
    }
    let instHtml = "";
    for (const ig of instGroups.values()) {
      instHtml += `<div class="account-inst-group">
        <div class="account-inst-head">
          <span class="account-inst-name">${esc(ig.name)}</span>
          <span class="account-inst-count">${ig.items.length}</span>
        </div>
        <div class="accounts-grid">
          ${ig.items.map(acc => buildAccountCardHtml(acc, { showSort: ACCOUNT_SORT_MODE })).join("")}
        </div>
      </div>`;
    }
    html += `<div class="account-group-section">
      <div class="account-group-head">
        <h2 class="account-group-title">${esc(gName)} <span class="account-group-count">${items.length}</span></h2>
      </div>
      <div class="account-inst-grid">
        ${instHtml}
      </div>
    </div>`;
  }
  container.innerHTML = html || '<div class="empty-row">尚無已匯入的帳戶</div>';
}

function fmtNumber(val, digits = 2) {
  if (val === null || val === undefined || val === "") return "—";
  const num = Number(val);
  if (!Number.isFinite(num)) return esc(val);
  return num.toLocaleString("zh-TW", { minimumFractionDigits: 0, maximumFractionDigits: digits });
}

function pnlClass(val) {
  const num = Number(val);
  if (!Number.isFinite(num) || num === 0) return "muted";
  return num > 0 ? "expense-text" : "income-text";
}

function fmtSecCond(raw) {
  const key = String(raw || "Cash").split(".").pop().trim();
  const map = {
    Cash: "現股",
    MarginTrading: "融資",
    ShortSelling: "融券",
    DayTrade: "當沖",
  };
  return map[key] || key || "現股";
}

function fmtSecDirection(raw) {
  const key = String(raw || "Buy").split(".").pop().trim();
  const map = {
    Buy: "買進",
    Sell: "賣出",
  };
  return map[key] || key || "買進";
}

function fmtStockLabel(code, name) {
  const c = String(code || "").trim();
  const n = String(name || "").trim();
  if (n && n !== c) {
    return `<strong class="mono">${esc(c)}</strong> <span class="muted" style="font-size:12.5px;">${esc(n)}</span>`;
  }
  return `<strong class="mono">${esc(c)}</strong>`;
}

function renderSecuritiesAccountDetail(acc) {
  const secSection = document.getElementById("securitiesDetailSection");
  const posBody = document.getElementById("secPositionsBody");
  const posSumEl = document.getElementById("secPositionsSummary");
  const settleBody = document.getElementById("secSettlementsBody");
  const tradesBody = document.getElementById("secTradesBody");
  const tradesSumEl = document.getElementById("secTradesSummary");
  const plBody = document.getElementById("secPlBody");
  const plSumEl = document.getElementById("secPlSummary");
  if (!secSection || !posBody || !settleBody || !plBody) return;

  secSection.hidden = false;
  const aid = Number(acc.id);
  const positions = (SECURITIES_DATA.positions || []).filter(p => Number(p.account_id) === aid);
  const settlements = (SECURITIES_DATA.settlements || []).filter(s => Number(s.account_id) === aid);
  const trades = (SECURITIES_DATA.trades || []).filter(tr => Number(tr.account_id) === aid);
  const profitLoss = (SECURITIES_DATA.profit_loss || []).filter(pl => Number(pl.account_id) === aid);

  const totalMarketValue = positions.reduce(
    (sum, p) => sum + (Number(p.last_price) || 0) * (Number(p.quantity_shares) || 0),
    0
  );
  const totalUnrealized = positions.reduce((sum, p) => sum + (Number(p.pnl) || 0), 0);
  if (posSumEl) {
    posSumEl.textContent = positions.length
      ? `共 ${positions.length} 檔 · 總市值 ${fmtMoney(totalMarketValue, false)} · 合計未實現損益 ${fmtMoney(totalUnrealized, true)}`
      : "目前無庫存部位";
  }
  if (!positions.length) {
    posBody.innerHTML = '<tr><td colspan="8" class="empty-row">此證券帳戶目前沒有庫存資料（請點右上角「立即同步證券帳務」或執行 CLI 同步）</td></tr>';
  } else {
    posBody.innerHTML = positions.map(p => `<tr>
      <td class="nowrap">${fmtStockLabel(p.code, p.stock_name)}</td>
      <td>${esc(fmtSecCond(p.cond))}</td>
      <td>${esc(fmtSecDirection(p.direction))}</td>
      <td class="right mono">${fmtNumber(p.quantity_shares, 0)}</td>
      <td class="right mono">${fmtNumber(p.avg_price, 2)}</td>
      <td class="right mono">${fmtNumber(p.last_price, 2)}</td>
      <td class="right mono ${pnlClass(p.pnl)}">${fmtMoney(p.pnl, true)}</td>
      <td class="muted nowrap">${esc(fmtTime(p.snapshot_at || ""))}</td>
    </tr>`).join("");
  }

  if (!settlements.length) {
    settleBody.innerHTML = '<tr><td colspan="4" class="empty-row">目前沒有待交割款資料</td></tr>';
  } else {
    settleBody.innerHTML = settlements.map(s => `<tr>
      <td><span class="badge neutral">${esc(s.slot)}</span></td>
      <td class="mono">${esc(s.settle_day)}</td>
      <td class="right mono ${pnlClass(s.amount)}">${fmtMoney(s.amount, true)}</td>
      <td class="muted nowrap">${esc(fmtTime(s.synced_at || ""))}</td>
    </tr>`).join("");
  }

  if (tradesBody) {
    const netTradeAmt = trades.reduce((sum, tr) => sum + (Number(tr.amount) || 0), 0);
    if (tradesSumEl) {
      tradesSumEl.textContent = trades.length
        ? `共 ${trades.length} 筆 · 成交金額淨額 ${fmtMoney(netTradeAmt, true)}（未含手續費／證交稅）`
        : "尚無成交紀錄（Shioaji 僅回傳當日委託與成交，歷史紀錄需定期同步或對帳單匯入）";
    }
    if (!trades.length) {
      tradesBody.innerHTML = '<tr><td colspan="8" class="empty-row">尚無買進／賣出成交紀錄</td></tr>';
    } else {
      tradesBody.innerHTML = trades.map(tr => `<tr>
        <td class="mono nowrap">${esc(fmtTime(tr.trade_datetime || tr.trade_date || "—"))}</td>
        <td class="nowrap">${fmtStockLabel(tr.code, tr.stock_name)}</td>
        <td>${esc(fmtSecDirection(tr.action))}</td>
        <td>${esc(fmtSecCond(tr.cond))}</td>
        <td class="right mono">${fmtNumber(tr.quantity_shares, 0)}</td>
        <td class="right mono">${fmtNumber(tr.price, 2)}</td>
        <td class="right mono ${pnlClass(tr.amount)}">${fmtMoney(tr.amount, true)}</td>
        <td class="mono muted nowrap">${esc([tr.order_no, tr.deal_seq].filter(Boolean).join(" / ") || "—")}</td>
      </tr>`).join("");
    }
  }

  const totalRealized = profitLoss.reduce((sum, r) => sum + (Number(r.pnl) || 0), 0);
  if (plSumEl) {
    plSumEl.textContent = profitLoss.length
      ? `共 ${profitLoss.length} 筆 · 合計已實現損益 ${fmtMoney(totalRealized, true)}`
      : "近 90 天內無已實現損益紀錄";
  }
  if (!profitLoss.length) {
    plBody.innerHTML = '<tr><td colspan="9" class="empty-row">近 90 天內尚無已實現損益紀錄</td></tr>';
  } else {
    plBody.innerHTML = profitLoss.map(r => `<tr>
      <td class="mono nowrap">${esc(r.trade_date || "—")}</td>
      <td class="nowrap">${fmtStockLabel(r.code, r.stock_name)}</td>
      <td>${esc(fmtSecCond(r.cond))}</td>
      <td class="right mono">${fmtNumber(r.quantity, 0)}</td>
      <td class="right mono">${fmtNumber(r.price, 2)}</td>
      <td class="right mono muted">${fmtMoney(r.fee, false)}</td>
      <td class="right mono muted">${fmtMoney(r.tax, false)}</td>
      <td class="right mono ${pnlClass(r.pnl)}">${fmtMoney(r.pnl, true)}</td>
      <td class="right mono ${pnlClass(r.pr_ratio)}">${fmtNumber(Number(r.pr_ratio || 0) * 100, 2)}%</td>
    </tr>`).join("");
  }
}

async function syncSecuritiesFromUI() {
  const btn = document.getElementById("secSyncBtn");
  const toast = document.getElementById("secSyncToast");
  const toastText = document.getElementById("secSyncToastText");
  if (btn) btn.disabled = true;
  if (toast && toastText) {
    toast.hidden = false;
    toastText.textContent = "正在同步永豐金證券帳務（純查詢唯讀）...";
  }
  try {
    const resp = await fetch("/api/securities/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({}),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      throw new Error(res.error || "同步失敗");
    }
    if (res.data) applyDashboardData(res.data);
    if (res.securities) SECURITIES_DATA = res.securities;
    renderAccountDetail();
    if (toast && toastText) {
      const items = res.results || [];
      const totalPos = items.reduce((s, r) => s + (Number(r.positions_count) || 0), 0);
      const totalTrades = items.reduce((s, r) => s + (Number(r.trades_inserted) || 0), 0);
      const totalPl = items.reduce((s, r) => s + (Number(r.profit_loss_inserted) || 0), 0);
      toastText.textContent = `同步完成：庫存 ${totalPos} 檔、新增成交 ${totalTrades} 筆、新增已實現損益 ${totalPl} 筆。`;
    }
  } catch (err) {
    if (toast && toastText) {
      toastText.textContent = `同步失敗：${err.message || err}`;
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

let currentBankModalTx = null;

function toggleBankAliasPanel(forceOpen) {
  if (ACTIVE_PAGE !== "naming") {
    ACTIVE_PAGE = "naming";
    switchPageView();
  }
  const panel = document.getElementById("bankAliasPanel");
  if (!panel) return;
  panel.hidden = false;
  renderBankAliases();
  if (forceOpen !== false) {
    panel.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

let ACTIVE_NAMING_TAB = "branch";

function isBranchPattern(pattern) {
  const p = String(pattern || "").trim();
  return /^\d{3,6}$/.test(p);
}

function switchNamingTab(tabName) {
  ACTIVE_NAMING_TAB = tabName || "branch";
  document.querySelectorAll("[data-naming-tab]").forEach(btn => {
    btn.classList.toggle("active", btn.getAttribute("data-naming-tab") === ACTIVE_NAMING_TAB);
  });
  const map = {
    branch: "namingTabBranch",
    account: "namingTabAccount",
    own: "namingTabOwn",
    youbike: "namingTabYoubike",
    merchant: "namingTabMerchant",
  };
  for (const [k, id] of Object.entries(map)) {
    const el = document.getElementById(id);
    if (el) el.hidden = k !== ACTIVE_NAMING_TAB;
  }
  renderBankAliases();
  if (ACTIVE_NAMING_TAB === "own") {
    loadAndRenderOwnAccounts();
  }
}

function renderBankAliases() {
  populateBankDatalists();
  const aliases = BANK_DATA.aliases || [];
  const branchAliases = aliases.filter(a => isBranchPattern(a.account_pattern));
  const accountAliases = aliases.filter(a => !isBranchPattern(a.account_pattern));

  const renderBranchRows = (list) => {
    const body = document.getElementById("branchAliasBody");
    if (!body) return;
    if (!list.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty-row">尚未設定任何分行／郵局局號命名</td></tr>';
      return;
    }
    body.innerHTML = list.map(a => `
      <tr>
        <td class="mono">${esc(a.bank_code || "不限")}</td>
        <td class="mono">${esc(a.account_pattern || "")}</td>
        <td>${esc(a.alias || "")}</td>
        <td class="muted">${esc(a.note || "")}</td>
        <td class="center">
          <button type="button" class="mini-btn" onclick="prefillBankAlias(${Number(a.id)})">編輯</button>
          <button type="button" class="mini-btn" onclick="deleteBankCounterpartyAlias(${Number(a.id)})">刪除</button>
        </td>
      </tr>
    `).join("");
  };

  const renderAccountRows = (list) => {
    const body = document.getElementById("bankAliasBody");
    if (!body) return;
    if (!list.length) {
      body.innerHTML = '<tr><td colspan="7" class="empty-row">尚未設定任何銀行帳號命名</td></tr>';
      return;
    }
    body.innerHTML = list.map(a => {
      const isOwn = Boolean(a.is_own_account);
      const typeBadge = isOwn
        ? '<span class="badge accent" style="font-size:11px;">本人帳號</span>'
        : '<span class="muted" style="font-size:11.5px;">對方帳號</span>';
      const defCat = a.default_category || (isOwn ? "帳戶互轉" : "");
      return `
      <tr>
        <td class="mono">${esc(a.bank_code || "不限")}</td>
        <td class="mono">${esc(a.account_pattern || "")}</td>
        <td>${esc(a.alias || "")}</td>
        <td class="center">${typeBadge}</td>
        <td>${esc(defCat || "—")}</td>
        <td class="muted">${esc(a.note || "")}</td>
        <td class="center">
          <button type="button" class="mini-btn" onclick="prefillBankAlias(${Number(a.id)})">編輯</button>
          <button type="button" class="mini-btn" onclick="deleteBankCounterpartyAlias(${Number(a.id)})">刪除</button>
        </td>
      </tr>`;
    }).join("");
  };

  populateOwnAccountSourceSelect();
  renderBranchRows(branchAliases);
  renderAccountRows(accountAliases);
  renderCodeMapTables();
}

function populateOwnAccountSourceSelect() {
  const sel = document.getElementById("bankAliasSourceAccount");
  if (!sel) return;
  const currentVal = sel.value;
  const bankAccts = (BANK_DATA.accounts || []).slice();
  const opts = ['<option value="">（選填）從已同步帳號帶入為本人帳號...</option>'];
  for (const acc of bankAccts) {
    const label = `${acc.institution_code || ""} ${acc.alias || acc.masked_no || ""} (${acc.masked_no || ""})`.trim();
    opts.push(`<option value="${Number(acc.id)}">${esc(label)}</option>`);
  }
  sel.innerHTML = opts.join("");
  if (currentVal && bankAccts.some(a => String(a.id) === String(currentVal))) {
    sel.value = currentVal;
  }
}

function onSelectOwnAccountSource() {
  const sel = document.getElementById("bankAliasSourceAccount");
  if (!sel || !sel.value) return;
  const acc = (BANK_DATA.accounts || []).find(a => String(a.id) === String(sel.value));
  if (!acc) return;
  const codeEl = document.getElementById("bankAliasBankCode");
  const patEl = document.getElementById("bankAliasPattern");
  const nameEl = document.getElementById("bankAliasName");
  const ownEl = document.getElementById("bankAliasIsOwn");
  const catEl = document.getElementById("bankAliasDefaultCategory");
  if (codeEl) codeEl.value = acc.institution_code || "";
  if (patEl && !patEl.value) patEl.value = acc.masked_no || "";
  if (nameEl) nameEl.value = acc.alias || "";
  if (ownEl) ownEl.checked = true;
  if (catEl && !catEl.value) catEl.value = "帳戶互轉";
}

function onToggleOwnAccountCheck() {
  const ownEl = document.getElementById("bankAliasIsOwn");
  const catEl = document.getElementById("bankAliasDefaultCategory");
  if (ownEl && ownEl.checked && catEl && !catEl.value.trim()) {
    catEl.value = "帳戶互轉";
  }
}

function renderCodeMapTables() {
  const ybBody = document.getElementById("youbikeCodeBody");
  if (ybBody) {
    const ybEntries = Object.entries(CODE_MAP.YOUBIKE || {}).sort((a, b) => a[0].localeCompare(b[0]));
    if (!ybEntries.length) {
      ybBody.innerHTML = '<tr><td colspan="3" class="empty-row">尚未設定任何 YouBike 站點代碼</td></tr>';
    } else {
      ybBody.innerHTML = ybEntries.map(([code, name]) => `
        <tr>
          <td class="mono">${esc(code)}</td>
          <td>${esc(name || "")}</td>
          <td class="center">
            <button type="button" class="mini-btn" onclick='prefillCodeMap("YOUBIKE", ${JSON.stringify(code)}, ${JSON.stringify(name || "")})'>編輯</button>
            <button type="button" class="mini-btn" onclick='deleteCodeMapItem("YOUBIKE", ${JSON.stringify(code)})'>刪除</button>
          </td>
        </tr>
      `).join("");
    }
  }

  const mBody = document.getElementById("merchantCodeBody");
  if (mBody) {
    const nsLabels = { MCDONALDS: "麥當勞", BUS: "客運站點", CONVENIENCE: "超商簡稱" };
    const rows = [];
    for (const ns of ["MCDONALDS", "BUS", "CONVENIENCE"]) {
      const mapping = CODE_MAP[ns] || {};
      for (const [code, name] of Object.entries(mapping).sort((a, b) => a[0].localeCompare(b[0]))) {
        rows.push({ ns, label: nsLabels[ns] || ns, code, name });
      }
    }
    if (!rows.length) {
      mBody.innerHTML = '<tr><td colspan="4" class="empty-row">尚未設定任何商家／分店代碼</td></tr>';
    } else {
      mBody.innerHTML = rows.map(r => `
        <tr>
          <td>${esc(r.label)}</td>
          <td class="mono">${esc(r.code)}</td>
          <td>${esc(r.name || "")}</td>
          <td class="center">
            <button type="button" class="mini-btn" onclick='prefillCodeMap(${JSON.stringify(r.ns)}, ${JSON.stringify(r.code)}, ${JSON.stringify(r.name || "")})'>編輯</button>
            <button type="button" class="mini-btn" onclick='deleteCodeMapItem(${JSON.stringify(r.ns)}, ${JSON.stringify(r.code)})'>刪除</button>
          </td>
        </tr>
      `).join("");
    }
  }
}

function prefillCodeMap(ns, code, name) {
  if (ns === "YOUBIKE") {
    switchNamingTab("youbike");
    const cEl = document.getElementById("youbikeCodeInput");
    const nEl = document.getElementById("youbikeNameInput");
    if (cEl) cEl.value = code || "";
    if (nEl) nEl.value = name || "";
  } else {
    switchNamingTab("merchant");
    const nsEl = document.getElementById("merchantCodeNsSelect");
    const cEl = document.getElementById("merchantCodeInput");
    const nEl = document.getElementById("merchantNameInput");
    if (nsEl) nsEl.value = ns || "MCDONALDS";
    if (cEl) cEl.value = code || "";
    if (nEl) nEl.value = name || "";
  }
}

async function saveCodeMapForm(ns, codeInputId, nameInputId, errElId = "youbikeCodeError") {
  const errEl = document.getElementById(errElId);
  if (errEl) { errEl.hidden = true; errEl.textContent = ""; }
  const code = (document.getElementById(codeInputId)?.value || "").trim().toUpperCase();
  const label = (document.getElementById(nameInputId)?.value || "").trim();
  if (!code) {
    if (errEl) { errEl.textContent = "請填寫代碼。"; errEl.hidden = false; }
    return;
  }
  try {
    const resp = await fetch("/api/codemap/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ namespace: ns, code, label }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      if (errEl) { errEl.textContent = res.error || "儲存失敗"; errEl.hidden = false; }
      return;
    }
    CODE_MAP = res.code_map || CODE_MAP;
    const cEl = document.getElementById(codeInputId);
    const nEl = document.getElementById(nameInputId);
    if (cEl) cEl.value = "";
    if (nEl) nEl.value = "";
    renderCodeMapTables();
  } catch (e) {
    if (errEl) { errEl.textContent = "網路錯誤，請確認本機伺服器已啟動。"; errEl.hidden = false; }
  }
}

function saveMerchantCodeForm() {
  const ns = (document.getElementById("merchantCodeNsSelect")?.value || "MCDONALDS").trim();
  return saveCodeMapForm(ns, "merchantCodeInput", "merchantNameInput", "merchantCodeError");
}

async function deleteCodeMapItem(ns, code) {
  if (!confirm(`確定要刪除代碼「${code}」嗎？`)) return;
  try {
    const resp = await fetch("/api/codemap/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ namespace: ns, code }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) return;
    CODE_MAP = res.code_map || CODE_MAP;
    renderCodeMapTables();
  } catch (_) {}
}

function prefillBankAlias(id) {
  const a = (BANK_DATA.aliases || []).find(x => Number(x.id) === Number(id));
  if (!a) return;
  const isBranch = isBranchPattern(a.account_pattern);
  switchNamingTab(isBranch ? "branch" : "account");
  if (isBranch) {
    document.getElementById("branchAliasBankCode").value = a.bank_code || "";
    document.getElementById("branchAliasPattern").value = a.account_pattern || "";
    document.getElementById("branchAliasName").value = a.alias || "";
    document.getElementById("branchAliasNote").value = a.note || "";
  } else {
    document.getElementById("bankAliasBankCode").value = a.bank_code || "";
    document.getElementById("bankAliasPattern").value = a.account_pattern || "";
    document.getElementById("bankAliasName").value = a.alias || "";
    document.getElementById("bankAliasNote").value = a.note || "";
    const ownEl = document.getElementById("bankAliasIsOwn");
    if (ownEl) ownEl.checked = Boolean(a.is_own_account);
    const catEl = document.getElementById("bankAliasDefaultCategory");
    if (catEl) catEl.value = a.default_category || (a.is_own_account ? "帳戶互轉" : "");
    const srcEl = document.getElementById("bankAliasSourceAccount");
    if (srcEl) srcEl.value = a.source_account_id ? String(a.source_account_id) : "";
  }
  toggleBankAliasPanel(true);
}

async function saveBankCounterpartyAlias(kind = "account") {
  const isBranch = kind === "branch";
  const prefix = isBranch ? "branchAlias" : "bankAlias";
  const errEl = document.getElementById(`${prefix}Error`);
  if (errEl) { errEl.hidden = true; errEl.textContent = ""; }
  const bank_code = (document.getElementById(`${prefix}BankCode`)?.value || "").trim();
  const account_pattern = (document.getElementById(`${prefix}Pattern`)?.value || "").trim();
  const alias = (document.getElementById(`${prefix}Name`)?.value || "").trim();
  const note = (document.getElementById(`${prefix}Note`)?.value || "").trim();
  const is_own_account = !isBranch && Boolean(document.getElementById("bankAliasIsOwn")?.checked);
  const srcVal = !isBranch ? (document.getElementById("bankAliasSourceAccount")?.value || "").trim() : "";
  const source_account_id = srcVal && /^\d+$/.test(srcVal) ? Number(srcVal) : null;
  let default_category = !isBranch ? (document.getElementById("bankAliasDefaultCategory")?.value || "").trim() : "";
  if (is_own_account && !default_category) default_category = "帳戶互轉";
  if (!account_pattern || !alias) {
    if (errEl) { errEl.textContent = "請填寫代碼／帳號與顯示名稱。"; errEl.hidden = false; }
    return;
  }
  try {
    const resp = await fetch("/api/bank/counterparties/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({
        bank_code,
        account_pattern,
        alias,
        note,
        is_own_account,
        source_account_id,
        default_category,
      }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      if (errEl) { errEl.textContent = res.error || "儲存失敗"; errEl.hidden = false; }
      return;
    }
    BANK_DATA = res.bank || BANK_DATA;
    document.getElementById(`${prefix}BankCode`).value = "";
    document.getElementById(`${prefix}Pattern`).value = "";
    document.getElementById(`${prefix}Name`).value = "";
    document.getElementById(`${prefix}Note`).value = "";
    if (!isBranch) {
      const ownEl = document.getElementById("bankAliasIsOwn");
      if (ownEl) ownEl.checked = false;
      const catEl = document.getElementById("bankAliasDefaultCategory");
      if (catEl) catEl.value = "";
      const srcEl = document.getElementById("bankAliasSourceAccount");
      if (srcEl) srcEl.value = "";
    }
    renderBankAliases();
    if (typeof renderAccountDetail === "function") renderAccountDetail();
    if (typeof renderRows === "function") renderRows();
  } catch (e) {
    if (errEl) { errEl.textContent = "網路錯誤，請確認本機伺服器已啟動。"; errEl.hidden = false; }
  }
}

function toggleInlineBankAliasForm() {
  const box = document.getElementById("bankInlineAliasBox");
  const statusEl = document.getElementById("inlineAliasStatus");
  if (!box || !currentBankModalTx) return;
  populateBankDatalists();
  if (statusEl) { statusEl.hidden = true; statusEl.textContent = ""; }
  const willShow = box.hidden;
  box.hidden = !willShow;
  if (!willShow) return;
  const tx = currentBankModalTx;
  const useAcct = Boolean(tx.counterparty_account);
  const bankCode = useAcct ? (tx.counterparty_bank_code || "") : (tx.institution_code || "700");
  const pattern = useAcct ? (tx.counterparty_account || "") : (tx.branch_code || "");
  document.getElementById("inlineAliasBankCode").value = bankCode;
  document.getElementById("inlineAliasPattern").value = pattern;
  document.getElementById("inlineAliasName").value = tx.resolved_counterparty_name || tx.counterparty_name || "";
  document.getElementById("inlineAliasNote").value = "";
  document.getElementById("inlineAliasName").focus();
}

async function saveInlineBankAlias() {
  const statusEl = document.getElementById("inlineAliasStatus");
  const showStatus = (msg, isErr = false) => {
    if (!statusEl) return;
    statusEl.textContent = msg;
    statusEl.style.color = isErr ? "#b91c1c" : "#15803d";
    statusEl.hidden = false;
  };
  const bank_code = (document.getElementById("inlineAliasBankCode")?.value || "").trim();
  const account_pattern = (document.getElementById("inlineAliasPattern")?.value || "").trim();
  const alias = (document.getElementById("inlineAliasName")?.value || "").trim();
  const note = (document.getElementById("inlineAliasNote")?.value || "").trim();
  if (!account_pattern || !alias) {
    showStatus("請填寫帳號／局號與顯示名稱。", true);
    return;
  }
  try {
    const resp = await fetch("/api/bank/counterparties/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ bank_code, account_pattern, alias, note }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      showStatus(res.error || "儲存失敗", true);
      return;
    }
    BANK_DATA = res.bank || BANK_DATA;
    showStatus(`已儲存「${account_pattern} → ${alias}」，畫面已原地更新！`);
    renderBankAliases();
    const acc = ACCOUNTS_DATA.find(a => Number(a.id) === SELECTED_ACCOUNT_ID);
    if (acc && typeof renderBankAccountDetail === "function") renderBankAccountDetail(acc);
    if (typeof renderRows === "function") renderRows();
  } catch (e) {
    showStatus("網路錯誤，請確認本機伺服器已啟動。", true);
  }
}

async function deleteBankCounterpartyAlias(id) {
  if (!confirm("確定要刪除此筆命名／本人帳號設定嗎？")) return;
  try {
    const resp = await fetch("/api/bank/counterparties/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ id }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) return;
    BANK_DATA = res.bank || BANK_DATA;
    renderBankAliases();
    if (ACTIVE_PAGE === "own_accounts") loadAndRenderOwnAccounts();
    renderAccountDetail();
  } catch (_) {}
}

function openBankTxDetailModal(txId) {
  const tx = (BANK_DATA.transactions || []).find(t => Number(t.id) === Number(txId));
  const modal = document.getElementById("bankTxDetailModal");
  const body = document.getElementById("bankTxDetailBody");
  if (!tx || !modal || !body) return;
  currentBankModalTx = tx;
  const feeVal = Number(tx.fee || 0);
  let rawLines = [];
  let rawFormatted = formatBankRawPipe(tx.raw_json);
  try {
    const parsed = JSON.parse(tx.raw_json || "[]");
    if (Array.isArray(parsed)) rawLines = parsed;
  } catch (_) {
    // 非 JSON 維持 rawFormatted 原文
  }
  // 嘗試從原始列或既有欄位補齊轉出入銀行與手續費備註（對齊 post_office_showcase.html）
  let machinePeerBank = tx.machine_peer_bank || "";
  let feeNotes = tx.fee_notes || "";
  if (rawLines.length) {
    for (const row of rawLines) {
      if (!Array.isArray(row)) continue;
      const sum = String(row[1] || "").replace(/[\s\u3000]+/g, "");
      const rem = String(row[6] || "").trim();
      if (sum === "手續費" && rem) {
        const m1 = rem.match(/^([A-Za-z0-9]{3})([A-Za-z0-9]{3})-([A-Za-z0-9]+)$/);
        const m2 = rem.match(/^([A-Za-z0-9]{2,4})-([A-Za-z0-9]{2,4})-([A-Za-z0-9]+)$/);
        if (m1 && !machinePeerBank) machinePeerBank = m1[1].toUpperCase();
        else if (m2 && !machinePeerBank) machinePeerBank = m2[1].toUpperCase();
        else if (!feeNotes && !m1 && !m2) feeNotes = rem;
      }
    }
  }
  const rawRowCount = tx.raw_row_count || (rawLines.length > 0 ? rawLines.length : 1);
  const bankLabel = [tx.counterparty_bank_code, tx.counterparty_bank_name].filter(Boolean).join(" ") || "—";
  const memoCombined = [tx.remark, tx.memo].filter(Boolean).join("") || "—";
  const kv = [
    ["交易時間", tx.tx_datetime || tx.tx_date || "—"],
    ["交易類別", tx.summary || "—"],
    ["對方銀行", bankLabel],
    ["對方帳號", tx.counterparty_account || "—"],
    ["票號", tx.check_no || "—"],
    ["對方戶名（解析）", tx.resolved_counterparty_name || tx.counterparty_name || "—"],
    ["郵局局號（6碼）", tx.branch_code || "—"],
    ["轉出入銀行", machinePeerBank || "—"],
    ["機器行", tx.machine_bank_code || "—"],
    ["機器號碼／設備代號", tx.machine_id || "—"],
    ["手續費", `${feeVal} 元`],
    ["交易序號", tx.tx_seq || "—"],
    ["手續費備註", feeNotes || "—"],
    ["備註／附言", memoCombined],
    ["原始合併列數", `${rawRowCount} 列`],
  ];
  const rawTableHtml = `<div style="margin-top:14px;">
    <div style="font-weight:600; font-size:13px; margin-bottom:6px; color:#334155;">原始同步資料</div>
    <table class="sub-table">
      <thead><tr><th>唯一代碼 / 序號</th><th>同步時間</th><th>原始時間</th><th>原始摘要</th></tr></thead>
      <tbody><tr>
        <td class="nowrap">${formatUniqueCode({ id: tx.id, seq: tx.tx_seq || "", dedup_hash: tx.dedup_hash || "" })}</td>
        <td class="muted nowrap">${esc(fmtTime(tx.synced_at || tx.created_at || "—"))}</td>
        <td class="nowrap">${esc(fmtTime(tx.tx_datetime || tx.tx_date || "—"))}</td>
        <td class="mono" style="white-space:pre-wrap; word-break:break-word;">${esc(rawFormatted || "—")}</td>
      </tr></tbody>
    </table>
  </div>`;
  body.innerHTML = `<div class="kv-grid">${kv.map(([k, v]) => `<div class="kv-key">${esc(k)}</div><div>${esc(v)}</div>`).join("")}</div>${rawTableHtml}`;
  const userNoteInput = document.getElementById("bankTxUserNoteInput");
  if (userNoteInput) userNoteInput.value = tx.user_note || "";
  const aliasBtn = document.getElementById("bankTxDetailAliasBtn");
  if (aliasBtn) aliasBtn.hidden = !(tx.counterparty_account || tx.branch_code);
  modal.hidden = false;
}

async function saveBankTxUserNote() {
  if (!currentBankModalTx) return;
  const input = document.getElementById("bankTxUserNoteInput");
  const note = input ? input.value.trim() : "";
  try {
    const res = await fetch("/api/bank/tx/note", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ bank_tx_id: Number(currentBankModalTx.id), user_note: note }),
    });
    const json = await res.json();
    if (!json.ok) {
      alert(json.error || "儲存個人備註失敗");
      return;
    }
    if (json.bank_data) BANK_DATA = json.bank_data;
    currentBankModalTx.user_note = note;
    const acc = ACCOUNTS_DATA.find(a => Number(a.id) === SELECTED_ACCOUNT_ID);
    if (acc) renderBankAccountDetail(acc);
    if (typeof renderRows === "function") renderRows();
    closeBankTxDetailModal();
  } catch (err) {
    alert("儲存個人備註失敗：" + err);
  }
}

const BANK_EDIT_FIELD_DEFS = [
  ["is_internal_transfer", "收支類型"],
  ["category", "分類"],
  ["summary", "交易類別（摘要）"],
  ["actual_merchant", "實際店家（業者，單筆）"],
  ["actual_branch", "實際據點／門市（單筆）"],
  ["counterparty_bank_code", "對方銀行代碼"],
  ["counterparty_bank_name", "對方銀行名稱"],
  ["counterparty_account", "對方帳號"],
  ["counterparty_name", "對方戶名"],
  ["branch_code", "分行／郵局局號"],
  ["check_no", "票號"],
  ["machine_bank_code", "機器行代碼"],
  ["machine_id", "機器號碼／設備代號"],
  ["fee", "手續費"],
  ["tx_seq", "交易序號"],
  ["remark", "備註（remark）"],
  ["memo", "附言（memo）"],
  ["user_note", "個人備註"],
];

let currentBankEditTx = null;
let currentBankEditInitial = {};

function buildGroupedCategoryOptionsHtml(selectedVal) {
  const groups = CATEGORY_GROUPS || {};
  const expense = Array.isArray(groups.expense) ? groups.expense : [];
  const income = Array.isArray(groups.income) ? groups.income : [];
  const transfer = Array.isArray(groups.transfer) ? groups.transfer : [];
  const used = new Set([...expense, ...income, ...transfer]);
  const others = (ALL_CATEGORIES || []).filter(c => !used.has(c));
  const cur = String(selectedVal || "");
  if (cur && !used.has(cur) && !others.includes(cur)) others.unshift(cur);

  const renderOpts = list => list
    .map(c => `<option value="${esc(c)}"${c === cur ? " selected" : ""}>${esc(c)}</option>`)
    .join("");

  const parts = [];
  if (expense.length) parts.push(`<optgroup label="支出">${renderOpts(expense)}</optgroup>`);
  if (income.length) parts.push(`<optgroup label="收入">${renderOpts(income)}</optgroup>`);
  if (transfer.length) parts.push(`<optgroup label="帳戶互轉／帳務">${renderOpts(transfer)}</optgroup>`);
  if (others.length) parts.push(`<optgroup label="其他">${renderOpts(others)}</optgroup>`);
  if (!parts.length) {
    return (ALL_CATEGORIES || []).map(c => `<option value="${esc(c)}"${c === cur ? " selected" : ""}>${esc(c)}</option>`).join("");
  }
  return parts.join("");
}

function syncBankNameFromCode() {
  const codeEl = document.getElementById("bankEdit_counterparty_bank_code");
  const nameEl = document.getElementById("bankEdit_counterparty_bank_name");
  if (!codeEl || !nameEl) return;
  const code = codeEl.value.trim();
  const match = getBankCatalog().find(b => String(b.code) === code);
  if (match && match.name) nameEl.value = match.name;
}

function syncBankCodeFromName() {
  const codeEl = document.getElementById("bankEdit_counterparty_bank_code");
  const nameEl = document.getElementById("bankEdit_counterparty_bank_name");
  if (!codeEl || !nameEl) return;
  const name = nameEl.value.trim();
  const match = getBankCatalog().find(b => b.name === name || b.short_name === name);
  if (match && match.code) codeEl.value = match.code;
}

function openEditFromBankDetailModal() {
  if (!currentBankModalTx) return;
  const id = Number(currentBankModalTx.id);
  closeBankTxDetailModal();
  openBankTxEditModal(id);
}

function closeAllBankCombos() {
  document.querySelectorAll(".bank-combo-menu").forEach(el => { el.hidden = true; });
}

function renderBankComboOptions(fieldKey, filterText = "") {
  const menu = document.getElementById(`bankComboMenu_${fieldKey}`);
  if (!menu) return;
  const q = String(filterText || "").trim().toLowerCase();
  const banks = getBankCatalog().filter(b => {
    if (!q) return true;
    return String(b.code || "").toLowerCase().includes(q)
      || String(b.name || "").toLowerCase().includes(q)
      || String(b.short_name || "").toLowerCase().includes(q);
  });
  if (!banks.length) {
    menu.innerHTML = '<div class="bank-combo-empty">找不到符合的銀行</div>';
    return;
  }
  menu.innerHTML = banks.map(b => {
    const codeJs = JSON.stringify(String(b.code || ""));
    const nameJs = JSON.stringify(String(b.name || ""));
    return `<div class="bank-combo-item" onmousedown='event.preventDefault(); selectBankComboOption("${fieldKey}", ${codeJs}, ${nameJs})'>
      <span class="bank-combo-item-code">${esc(b.code)}</span>
      <span>${esc(b.name)}</span>
    </div>`;
  }).join("");
}

function openBankCombo(fieldKey, showAll = false) {
  closeAllBankCombos();
  const menu = document.getElementById(`bankComboMenu_${fieldKey}`);
  const input = document.getElementById(`bankEdit_${fieldKey}`);
  if (!menu || !input) return;
  renderBankComboOptions(fieldKey, showAll ? "" : input.value);
  menu.hidden = false;
}

function toggleBankCombo(fieldKey) {
  const menu = document.getElementById(`bankComboMenu_${fieldKey}`);
  if (!menu) return;
  if (menu.hidden) {
    openBankCombo(fieldKey, true);
    const input = document.getElementById(`bankEdit_${fieldKey}`);
    if (input) input.focus();
  } else {
    menu.hidden = true;
  }
}

function selectBankComboOption(fieldKey, code, name) {
  const input = document.getElementById(`bankEdit_${fieldKey}`);
  if (!input) return;
  if (fieldKey === "counterparty_bank_code") {
    input.value = code;
    const nameEl = document.getElementById("bankEdit_counterparty_bank_name");
    if (nameEl) nameEl.value = name;
  } else if (fieldKey === "counterparty_bank_name") {
    input.value = name;
    const codeEl = document.getElementById("bankEdit_counterparty_bank_code");
    if (codeEl) codeEl.value = code;
  } else {
    input.value = code;
  }
  closeAllBankCombos();
}

function buildBankComboHtml(fieldKey, rawVal, placeholder, isMono = false) {
  const syncFn = fieldKey === "counterparty_bank_code"
    ? "syncBankNameFromCode();"
    : (fieldKey === "counterparty_bank_name" ? "syncBankCodeFromName();" : "");
  const monoCls = isMono ? ' class="acct-mono"' : "";
  return `<div class="bank-combo">
    <input id="bankEdit_${fieldKey}" type="text" value="${esc(rawVal)}" placeholder="${esc(placeholder)}" autocomplete="off"${monoCls}
      onfocus="openBankCombo('${fieldKey}', true)"
      oninput="${syncFn} renderBankComboOptions('${fieldKey}', this.value); document.getElementById('bankComboMenu_${fieldKey}').hidden = false;"
      onchange="${syncFn}"
      onblur="setTimeout(closeAllBankCombos, 120)" />
    <button type="button" class="bank-combo-btn" tabindex="-1" title="展開全部銀行清單" onmousedown="event.preventDefault(); toggleBankCombo('${fieldKey}')">▾</button>
    <div id="bankComboMenu_${fieldKey}" class="bank-combo-menu" hidden></div>
  </div>`;
}

function isEPaymentBankTx(tx) {
  if (!tx) return false;
  const providers = (EPAYMENTS_CONFIG && Array.isArray(EPAYMENTS_CONFIG.providers))
    ? EPAYMENTS_CONFIG.providers
    : [];
  if (!providers.length) return false;
  const bankCode = String(tx.counterparty_bank_code || "").trim();
  const haystack = [
    tx.summary,
    tx.counterparty_bank_name,
    tx.counterparty_name,
    tx.remark,
    tx.memo,
  ].map(v => String(v || "").trim()).filter(Boolean).join(" ").toLowerCase();

  for (const p of providers) {
    if (!p || typeof p !== "object") continue;
    // 銀行兼營電支（如 808 玉山）不可單靠銀行代碼判斷，避免一般轉帳誤判為電支
    if (p.service_type !== "bank_concurrent" && bankCode && String(p.code || "").trim() === bankCode) {
      return true;
    }
    const keywords = Array.isArray(p.keywords) ? p.keywords : [];
    for (const kw of keywords) {
      const k = String(kw || "").trim().toLowerCase();
      if (k && haystack.includes(k)) return true;
    }
  }
  return false;
}

function openBankTxEditModal(bankTxId) {
  const tx = (BANK_DATA.transactions || []).find(r => Number(r.id) === Number(bankTxId));
  if (!tx) return;
  populateBankDatalists();
  currentBankEditTx = tx;
  currentBankEditInitial = {};
  const container = document.getElementById("bankTxEditFields");
  const titleEl = document.getElementById("bankTxEditTitle");
  const modal = document.getElementById("bankTxEditModal");
  if (!container || !modal) return;
  if (titleEl) titleEl.textContent = `編輯銀行交易 #${tx.id}`;

  const w = Number(tx.withdrawal || 0);
  const d = Number(tx.deposit || 0);
  const flowLabel = d > 0 && w === 0 ? "收入" : "支出";

  const showActualMerchantFields = isEPaymentBankTx(tx)
    || Boolean(String(tx.actual_merchant || "").trim())
    || Boolean(String(tx.actual_branch || "").trim());
  const activeFieldDefs = showActualMerchantFields
    ? BANK_EDIT_FIELD_DEFS
    : BANK_EDIT_FIELD_DEFS.filter(([k]) => k !== "actual_merchant" && k !== "actual_branch");

  container.innerHTML = activeFieldDefs.map(([key, label]) => {
    const rawVal = key === "is_internal_transfer"
      ? (tx.is_internal_transfer ? "1" : "0")
      : (tx[key] !== null && tx[key] !== undefined ? String(tx[key]) : "");
    currentBankEditInitial[key] = rawVal;

    let controlHtml = "";
    if (key === "is_internal_transfer") {
      controlHtml = `<select id="bankEdit_${key}" style="flex:1; padding:6px 10px; border:1px solid #cbd5e1; border-radius:6px; font-size:13px;">
        <option value="0"${rawVal !== "1" ? " selected" : ""}>${esc(flowLabel)}（一般收支）</option>
        <option value="1"${rawVal === "1" ? " selected" : ""}>帳戶互轉（不計收支）</option>
      </select>`;
    } else if (key === "category") {
      controlHtml = `<select id="bankEdit_${key}" style="flex:1; padding:6px 10px; border:1px solid #cbd5e1; border-radius:6px; font-size:13px;">
        ${buildGroupedCategoryOptionsHtml(rawVal)}
      </select>`;
    } else if (key === "counterparty_bank_code") {
      controlHtml = buildBankComboHtml(key, rawVal, "輸入或搜尋銀行代碼…", true);
    } else if (key === "counterparty_bank_name") {
      controlHtml = buildBankComboHtml(key, rawVal, "輸入或搜尋銀行名稱…", false);
    } else if (key === "machine_bank_code") {
      controlHtml = buildBankComboHtml(key, rawVal, "輸入或搜尋機器行代碼…", true);
    } else {
      controlHtml = `<input id="bankEdit_${key}" type="text" value="${esc(rawVal)}" style="flex:1; padding:6px 10px; border:1px solid #cbd5e1; border-radius:6px; font-size:13px;" />`;
    }

    return `<div style="display:flex; align-items:center; gap:8px;">
      <label for="bankEdit_${key}" style="width:150px; flex-shrink:0; font-size:12.5px; color:#334155; font-weight:600;">${esc(label)}</label>
      ${controlHtml}
      <button type="button" class="mini-btn" onclick="revertBankEditField('${key}')">復原</button>
    </div>`;
  }).join("");

  modal.hidden = false;
}

function revertBankEditField(fieldKey) {
  const input = document.getElementById(`bankEdit_${fieldKey}`);
  if (!input) return;
  input.value = Object.prototype.hasOwnProperty.call(currentBankEditInitial, fieldKey)
    ? currentBankEditInitial[fieldKey]
    : "";
}

function closeBankTxEditModal() {
  const modal = document.getElementById("bankTxEditModal");
  if (modal) modal.hidden = true;
  currentBankEditTx = null;
  currentBankEditInitial = {};
}

async function saveBankTxEdit() {
  if (!currentBankEditTx) return;
  const fields = {};
  for (const [key] of BANK_EDIT_FIELD_DEFS) {
    const el = document.getElementById(`bankEdit_${key}`);
    if (el) fields[key] = el.value;
  }
  try {
    const res = await fetch("/api/bank/tx/edit", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ bank_tx_id: Number(currentBankEditTx.id), fields }),
    });
    const json = await res.json();
    if (!json.ok) {
      alert(json.error || "儲存銀行交易編輯失敗");
      return;
    }
    if (json.bank_data) BANK_DATA = json.bank_data;
    const acc = ACCOUNTS_DATA.find(a => Number(a.id) === SELECTED_ACCOUNT_ID);
    if (acc) renderBankAccountDetail(acc);
    if (typeof renderRows === "function") renderRows();
    closeBankTxEditModal();
  } catch (err) {
    alert("儲存銀行交易編輯失敗：" + err);
  }
}

async function renameCurrentAccount() {
  const acc = ACCOUNTS_DATA.find(a => Number(a.id) === SELECTED_ACCOUNT_ID);
  if (!acc) return;
  const currentName = acc.alias || acc.account_label || "";
  const nextName = window.prompt("請輸入新的帳戶顯示名稱：", currentName);
  if (nextName === null) return;
  const trimmed = nextName.trim();
  if (!trimmed) {
    alert("帳戶名稱不可為空。");
    return;
  }
  try {
    const res = await fetch("/api/accounts/rename", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ account_id: Number(acc.id), alias: trimmed }),
    });
    const json = await res.json();
    if (!json.ok) {
      alert(json.error || "修改帳戶名稱失敗");
      return;
    }
    if (json.data && Array.isArray(json.data.accounts)) ACCOUNTS_DATA = json.data.accounts;
    else acc.alias = trimmed;
    if (json.bank_data) BANK_DATA = json.bank_data;
    renderAccountDetail();
    if (typeof renderAccounts === "function") renderAccounts();
    if (typeof renderTransactions === "function") renderTransactions();
  } catch (err) {
    alert("修改帳戶名稱失敗：" + err);
  }
}

function closeBankTxDetailModal() {
  const modal = document.getElementById("bankTxDetailModal");
  if (modal) modal.hidden = true;
  const inlineBox = document.getElementById("bankInlineAliasBox");
  if (inlineBox) inlineBox.hidden = true;
  const statusEl = document.getElementById("inlineAliasStatus");
  if (statusEl) { statusEl.hidden = true; statusEl.textContent = ""; }
  currentBankModalTx = null;
}

function editAliasFromBankModal() {
  if (!currentBankModalTx) return;
  const tx = currentBankModalTx;
  closeBankTxDetailModal();
  const isBranchOnly = !tx.counterparty_account && Boolean(tx.branch_code);
  document.getElementById("bankAliasBankCode").value = isBranchOnly
    ? (tx.institution_code || "700")
    : (tx.counterparty_bank_code || "");
  document.getElementById("bankAliasPattern").value = isBranchOnly
    ? tx.branch_code
    : (tx.counterparty_account || "");
  document.getElementById("bankAliasName").value = tx.resolved_counterparty_name || tx.counterparty_name || "";
  document.getElementById("bankAliasNote").value = isBranchOnly ? "郵局局號" : "";
  toggleBankAliasPanel(true);
  document.getElementById("bankAliasName")?.focus();
}

const BANK_TYPICAL_ACCOUNT_LENGTHS = {
  "004": 12, "005": 12, "006": 13, "007": 11, "008": 12, "009": 14,
  "011": 14, "012": 14, "013": 12, "017": 11, "048": 14, "050": 11,
  "054": 12, "700": 14, "803": 12, "805": 14, "806": 13, "807": 14,
  "808": 13, "809": 14, "810": 14, "812": 14, "816": 14, "822": 12,
  "823": 10, "824": 12, "826": 14,
};
if (BANKS_CONFIG && Array.isArray(BANKS_CONFIG.banks)) {
  for (const b of BANKS_CONFIG.banks) {
    if (b && b.code && Number(b.typical_length) > 0) {
      BANK_TYPICAL_ACCOUNT_LENGTHS[String(b.code)] = Number(b.typical_length);
    }
  }
}

function shouldShowCounterpartyBankCode(account, bankCode) {
  const code = String(bankCode || "").trim();
  if (!code) return false;
  const acct = String(account || "").trim().toUpperCase();
  if (acct.startsWith("GR-") && code === "700") return false;
  return true;
}

function formatBankAccountHtml(account, bankCode = "") {
  const raw = String(account || "").trim();
  if (!/^[\d*]+$/.test(raw) || raw.length <= 4) return esc(raw);
  const acct = raw.length < 16 ? raw.padStart(16, "0") : raw;
  // 手機號碼轉帳：非 0 部分為 09xxxxxxxx（10 碼），前 6 碼淡化灰色、保留 10 碼手機號碼深色
  if (/^\d+$/.test(acct)) {
    const mobileMatch = acct.match(/^(0{6})(09\d{8})$/);
    if (mobileMatch) {
      return `<span class="acct-pad-zero" title="手機號碼轉帳">${esc(mobileMatch[1])}</span><span title="手機號碼轉帳">${esc(mobileMatch[2])}</span>`;
    }
  }
  const typicalLen = BANK_TYPICAL_ACCOUNT_LENGTHS[String(bankCode || "").trim()] || 12;
  if (acct.length <= typicalLen) return esc(acct);
  const padCount = acct.length - typicalLen;
  const leading = acct.slice(0, padCount);
  if (leading && /^0+$/.test(leading)) {
    return `<span class="acct-pad-zero">${esc(leading)}</span>${esc(acct.slice(padCount))}`;
  }
  const m = acct.match(/^(0+)([1-9*].*)$/);
  if (m) {
    return `<span class="acct-pad-zero">${esc(m[1])}</span>${esc(m[2])}`;
  }
  return esc(acct);
}

function renderBankAccountDetail(acc) {
  const bankSection = document.getElementById("bankDetailSection");
  const body = document.getElementById("bankTxBody");
  const sumEl = document.getElementById("bankTxSummary");
  if (!bankSection || !body) return;

  bankSection.hidden = false;
  const aid = Number(acc.id);
  const q = (document.getElementById("bankSearchInput")?.value || "").trim().toLowerCase();
  const rows = (BANK_DATA.transactions || []).filter(tx => {
    if (Number(tx.account_id) !== aid) return false;
    if (!q) return true;
    const hay = [
      tx.tx_datetime,
      tx.summary,
      tx.counterparty_bank_code,
      tx.counterparty_bank_name,
      tx.counterparty_account,
      tx.resolved_counterparty_name,
      tx.counterparty_name,
      tx.remark,
      tx.memo,
      tx.branch_code,
      tx.check_no,
      tx.tx_seq,
      tx.machine_id,
      tx.category,
    ].join(" ").toLowerCase();
    return hay.includes(q);
  });

  if (sumEl) sumEl.textContent = `共 ${rows.length} 筆明細`;
  renderBankAliases();
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="8" class="empty-row">此帳戶目前沒有符合條件的銀行交易明細</td></tr>';
    return;
  }

  body.innerHTML = rows.map(tx => {
    const w = Number(tx.withdrawal || 0);
    const d = Number(tx.deposit || 0);
    const fee = Number(tx.fee || 0);
    const wTxt = w > 0 ? `<span class="expense-text">${fmtMoney(-w, false)}</span>` : "—";
    const dTxt = d > 0 ? `<span class="income-text">${fmtMoney(d, false)}</span>` : "—";
    const balTxt = tx.balance_after !== null && tx.balance_after !== undefined ? fmtMoney(tx.balance_after, false) : "—";

    const bankPrefix = shouldShowCounterpartyBankCode(tx.counterparty_account, tx.counterparty_bank_code)
      ? `<span class="muted" style="margin-right:4px;">${esc(tx.counterparty_bank_code)}</span>`
      : "";
    let acctLine = "";
    let nameLine = "";
    if (tx.counterparty_account) {
      acctLine = `<div class="cell-primary acct-mono">${bankPrefix}${formatBankAccountHtml(tx.counterparty_account, tx.counterparty_bank_code)}</div>`;
      const peerName = tx.resolved_counterparty_name || tx.counterparty_name || "";
      if (peerName) {
        nameLine = `<div class="cell-sub">${esc(peerName)}</div>`;
      }
    } else if (tx.check_no) {
      acctLine = `<div class="cell-primary acct-mono">${esc(tx.check_no)}</div>`;
      nameLine = '<div class="cell-sub">票號</div>';
    } else if (tx.branch_code) {
      acctLine = `<div class="cell-primary acct-mono">${esc(tx.branch_code)}</div>`;
      const peerName = tx.resolved_counterparty_name || tx.counterparty_name || "";
      if (peerName) {
        nameLine = `<div class="cell-sub">${esc(peerName)}</div>`;
      }
    } else if (tx.tx_seq) {
      acctLine = `<div class="cell-primary acct-mono">${esc(tx.tx_seq)}</div>`;
    } else {
      acctLine = `<div class="cell-primary">${tx.counterparty_bank_name ? esc(tx.counterparty_bank_name) : "—"}</div>`;
    }

    const memoCombined = [tx.remark, tx.memo].filter(Boolean).join("");
    const feeTag = fee > 0 ? `<div class="cell-sub">手續費 ${fee} 元</div>` : "";
    const userNoteHtml = tx.user_note ? `<div class="cell-note">備註：${esc(tx.user_note)}</div>` : "";
    const noteCell = (memoCombined ? esc(memoCombined) : (tx.user_note ? "" : "—")) + feeTag + userNoteHtml;

    return `
      <tr>
        <td class="tx-e-time muted nowrap">${esc(fmtTimeWithWeekday(tx.tx_datetime || tx.tx_date || ""))}</td>
        <td class="nowrap">${esc(tx.summary || "—")}</td>
        <td>${acctLine}${nameLine}</td>
        <td>${noteCell}</td>
        <td class="right nowrap">${wTxt}</td>
        <td class="right nowrap">${dTxt}</td>
        <td class="right nowrap muted">${balTxt}</td>
        <td class="center nowrap">
          <button type="button" class="mini-btn" onclick="openBankTxDetailModal(${Number(tx.id)})">明細</button>
          <button type="button" class="mini-btn" onclick="openBankTxEditModal(${Number(tx.id)})">編輯</button>
        </td>
      </tr>
    `;
  }).join("");
}

function renderAccountDetail() {
  const acc = ACCOUNTS_DATA.find(a => Number(a.id) === SELECTED_ACCOUNT_ID);
  const titleEl = document.getElementById("accountDetailTitle");
  const subEl = document.getElementById("accountDetailSub");
  const balLabelEl = document.getElementById("accountDetailBalanceLabel");
  const balEl = document.getElementById("accountDetailBalance");
  const body = document.getElementById("accTxBody");
  const secSection = document.getElementById("securitiesDetailSection");
  const bankSection = document.getElementById("bankDetailSection");
  const eTicketCard = document.getElementById("eTicketTxCard");
  if (!body) return;

  if (!acc) {
    if (titleEl) titleEl.textContent = "找不到指定帳戶";
    if (subEl) subEl.textContent = "";
    if (balLabelEl) balLabelEl.textContent = "最新餘額";
    if (balEl) balEl.textContent = "—";
    if (secSection) secSection.hidden = true;
    if (bankSection) bankSection.hidden = true;
    if (eTicketCard) eTicketCard.hidden = false;
    body.innerHTML = '<tr><td colspan="8" class="empty-row">請返回帳戶列表重新選取</td></tr>';
    return;
  }
  if (titleEl) titleEl.textContent = `${acc.institution_name} · ${acc.alias || acc.account_label}`;
  if (balEl) balEl.textContent = fmtMoney(acc.last_balance, false);

  const accType = String(acc.account_type || "").toLowerCase();
  if (accType === "securities") {
    if (balLabelEl) balLabelEl.textContent = "持股總市值";
    if (subEl) subEl.textContent = `帳號：${acc.masked_no || "—"} · 最後同步：${fmtTime(acc.last_synced_at || "尚未同步")}`;
    if (bankSection) bankSection.hidden = true;
    if (eTicketCard) eTicketCard.hidden = true;
    renderSecuritiesAccountDetail(acc);
    return;
  }

  if (accType === "bank" || accType === "savings" || acc.institution_group === "銀行") {
    if (balLabelEl) balLabelEl.textContent = "最新餘額";
    if (subEl) subEl.textContent = `帳號：${acc.masked_no || "—"} · 最後同步：${fmtTime(acc.last_synced_at || "尚未同步")}`;
    if (secSection) secSection.hidden = true;
    if (eTicketCard) eTicketCard.hidden = true;
    renderBankAccountDetail(acc);
    return;
  }

  if (balLabelEl) balLabelEl.textContent = "最新餘額";
  if (secSection) secSection.hidden = true;
  if (bankSection) bankSection.hidden = true;
  if (eTicketCard) eTicketCard.hidden = false;
  if (subEl) subEl.textContent = `卡號：${acc.masked_no || "—"} · 共 ${acc.tx_count || 0} 筆原始明細`;

  const rows = getAccountDetailRows();
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="8" class="empty-row">此帳戶目前沒有符合條件的交易明細</td></tr>';
    return;
  }
  body.innerHTML = rows.map(tx => buildTxRowHtml(tx, { showInst: false, showAccount: false, showBalance: true })).join("");
}

function renderRawPage() {
  const body = document.getElementById("rawPageBody");
  if (!body) return;
  const q = (document.getElementById("rawSearchInput")?.value || "").trim().toLowerCase();
  const inst = document.getElementById("rawInstFilter")?.value || "";
  const accId = document.getElementById("rawAccountFilter")?.value || "";

  const rows = RAW_TX_DATA.filter(tx => {
    if (inst && tx.institution_name !== inst) return false;
    if (accId && String(tx.account_id) !== String(accId)) return false;
    if (!q) return true;
    const text = [
      tx.id,
      tx.seq,
      tx.dedup_hash,
      tx.synced_at,
      tx.tx_datetime,
      tx.institution_name,
      tx.account_label,
      tx.raw_tx_type,
      tx.raw_description,
      tx.location,
      tx.provider,
    ].join(" ").toLowerCase();
    return text.includes(q);
  });

  const bar = document.getElementById("rawSummaryBar");
  if (bar) {
    bar.innerHTML = `<span class="summary-chip">共 ${rows.length} 筆原始紀錄</span>`;
  }

  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="9" class="empty-row">沒有符合條件的原始紀錄</td></tr>';
    return;
  }

  body.innerHTML = rows.map(tx => {
    const amtNum = Number(tx.amount);
    const amtClass = amtNum < 0 ? "expense-text" : "income-text";
    return `<tr>
      <td class="nowrap">${formatUniqueCode(tx)}</td>
      <td class="muted nowrap">${esc(fmtTime(tx.synced_at || tx.created_at || "—"))}</td>
      <td class="nowrap">${esc(fmtTime(tx.tx_datetime))}</td>
      <td class="nowrap">${esc(tx.institution_name || "—")}</td>
      <td class="nowrap">${esc(tx.account_label || "—")}</td>
      <td class="nowrap"><span class="badge neutral">${esc(tx.raw_tx_type || tx.tx_type || "—")}</span></td>
      <td class="mono">${esc(tx.raw_description || "—")}</td>
      <td class="right nowrap ${amtClass}">${fmtMoney(tx.amount, true)}</td>
      <td class="right nowrap muted">${fmtMoney(tx.balance_after, false)}</td>
    </tr>`;
  }).join("");
}

function populateCustomRuleCategories() {
  const sel = document.getElementById("customRuleCategory");
  if (!sel) return;
  const prev = sel.value;
  const cats = ALL_CATEGORIES.length ? ALL_CATEGORIES : ["未分類"];
  sel.innerHTML = cats.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
  if (cats.includes(prev)) sel.value = prev;
}

function renderRulesPage() {
  populateCustomRuleCategories();
  renderBankAliases();
  const summary = document.getElementById("rulesSummaryBar");
  const customBody = document.getElementById("customRulesBody");
  const builtinBody = document.getElementById("builtinRulesBody");
  const builtinEnabled = BUILTIN_RULES.filter(r => r.enabled).length;
  const customEnabled = CUSTOM_RULES.filter(r => r.enabled).length;

  if (summary) {
    summary.innerHTML = [
      `<span class="summary-chip">自訂規則 ${CUSTOM_RULES.length} 條（啟用 ${customEnabled}）</span>`,
      `<span class="summary-chip">內建規則 ${BUILTIN_RULES.length} 條（啟用 ${builtinEnabled}）</span>`,
    ].join("");
  }

  if (customBody) {
    if (!CUSTOM_RULES.length) {
      customBody.innerHTML = '<tr><td colspan="6" class="empty-row">尚無使用者自訂規則，請於上方表單新增</td></tr>';
    } else {
      customBody.innerHTML = CUSTOM_RULES.map(r => {
        const disabledCls = r.enabled ? "" : "rule-disabled";
        const statusBadge = r.enabled
          ? '<span class="badge info">啟用中</span>'
          : '<span class="badge neutral">已停用</span>';
        const toggleLabel = r.enabled ? "停用" : "啟用";
        return `<tr class="${disabledCls}">
          <td><strong>${esc(r.keyword)}</strong></td>
          <td class="nowrap"><span class="badge info">${esc(r.category)}</span></td>
          <td class="center mono">${esc(r.priority)}</td>
          <td class="center">${statusBadge}</td>
          <td class="muted nowrap">${esc(fmtTime(r.updated_at || r.created_at || "—"))}</td>
          <td class="center nowrap">
            <button type="button" class="mini-btn" onclick="editCustomRule(${Number(r.id)})">修改</button>
            <button type="button" class="mini-btn ${r.enabled ? "warn-btn" : ""}" onclick="toggleCustomRule(${Number(r.id)}, ${r.enabled ? "false" : "true"})">${toggleLabel}</button>
            <button type="button" class="mini-btn danger-btn" onclick="deleteCustomRule(${Number(r.id)})">刪除</button>
          </td>
        </tr>`;
      }).join("");
    }
  }

  if (builtinBody) {
    const q = (document.getElementById("ruleSearchInput")?.value || "").trim().toLowerCase();
    const state = document.getElementById("ruleStateFilter")?.value || "";
    const filtered = BUILTIN_RULES.filter(r => {
      if (state === "enabled" && !r.enabled) return false;
      if (state === "disabled" && r.enabled) return false;
      if (!q) return true;
      return String(r.keyword || "").toLowerCase().includes(q) || String(r.category || "").toLowerCase().includes(q);
    });
    if (!filtered.length) {
      builtinBody.innerHTML = '<tr><td colspan="6" class="empty-row">沒有符合條件的內建規則</td></tr>';
    } else {
      builtinBody.innerHTML = filtered.map(r => {
        const disabledCls = r.enabled ? "" : "rule-disabled";
        const statusBadge = r.enabled
          ? '<span class="badge info">啟用中</span>'
          : '<span class="badge neutral">已停用</span>';
        const toggleLabel = r.enabled ? "停用" : "啟用";
        const jsKey = JSON.stringify(r.rule_key);
        return `<tr class="${disabledCls}">
          <td><span class="mono">${esc(r.keyword)}</span></td>
          <td class="nowrap"><span class="badge neutral">${esc(r.category)}</span></td>
          <td class="center mono">${esc(r.priority)}</td>
          <td class="center"><span class="badge neutral">內建唯讀</span></td>
          <td class="center">${statusBadge}</td>
          <td class="center nowrap">
            <button type="button" class="mini-btn ${r.enabled ? "warn-btn" : ""}" onclick='toggleBuiltinRule(${jsKey}, ${r.enabled ? "false" : "true"})'>${toggleLabel}</button>
          </td>
        </tr>`;
      }).join("");
    }
  }
}

function applyRulesPayload(res) {
  if (Array.isArray(res.builtin_rules)) {
    BUILTIN_RULES = res.builtin_rules;
    __DASH_DATA__.builtin_rules = BUILTIN_RULES;
  }
  if (Array.isArray(res.custom_rules)) {
    CUSTOM_RULES = res.custom_rules;
    __DASH_DATA__.custom_rules = CUSTOM_RULES;
  }
  renderRulesPage();
}

function editCustomRule(id) {
  const rule = CUSTOM_RULES.find(r => Number(r.id) === Number(id));
  if (!rule) return;
  editingCustomRuleId = Number(rule.id);
  document.getElementById("ruleFormTitle").textContent = `修改自訂規則 #${rule.id}`;
  document.getElementById("customRuleKeyword").value = rule.keyword || "";
  document.getElementById("customRuleCategory").value = rule.category || "";
  document.getElementById("customRulePriority").value = rule.priority ?? 15;
  document.getElementById("customRuleSubmitBtn").textContent = "儲存修改";
  document.getElementById("customRuleCancelBtn").hidden = false;
  setRuleFormError("");
}

function cancelCustomRuleEdit() {
  editingCustomRuleId = null;
  document.getElementById("ruleFormTitle").textContent = "新增使用者自訂規則";
  document.getElementById("customRuleKeyword").value = "";
  document.getElementById("customRulePriority").value = 15;
  document.getElementById("customRuleSubmitBtn").textContent = "新增規則";
  document.getElementById("customRuleCancelBtn").hidden = true;
  setRuleFormError("");
}

async function submitCustomRule() {
  if (!IS_EDITABLE) {
    setRuleFormError("目前為離線檢視模式；請執行 py -3.14 -m web.dashboard_server 後再新增或修改規則。");
    return;
  }
  const keyword = (document.getElementById("customRuleKeyword")?.value || "").trim();
  const category = (document.getElementById("customRuleCategory")?.value || "").trim();
  const priority = Number(document.getElementById("customRulePriority")?.value || 15);
  if (!keyword) {
    setRuleFormError("請輸入關鍵字。");
    return;
  }
  if (!category) {
    setRuleFormError("請選擇套用分類。");
    return;
  }
  setRuleFormError("");
  const payload = { keyword, category, priority };
  if (editingCustomRuleId !== null) payload.id = editingCustomRuleId;

  try {
    const resp = await fetch("/api/rules/custom/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify(payload),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      setRuleFormError(res.error || "儲存規則失敗。");
      return;
    }
    const wasEditing = editingCustomRuleId !== null;
    cancelCustomRuleEdit();
    applyRulesPayload(res);
    showRuleToast(wasEditing ? "已更新自訂規則，以下為影響預覽。" : "已新增自訂規則，以下為影響預覽。");
    await previewCurrentRules(null, "規則已儲存 · 過往交易影響預覽", true);
  } catch (err) {
    setRuleFormError(`連線失敗：${err}`);
  }
}

async function toggleCustomRule(id, enabled) {
  if (!IS_EDITABLE) {
    setRuleFormError("目前為離線檢視模式；請改以 web.dashboard_server 開啟。");
    return;
  }
  try {
    const resp = await fetch("/api/rules/custom/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ id: Number(id), enabled: Boolean(enabled) }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      setRuleFormError(res.error || "更新自訂規則狀態失敗。");
      return;
    }
    applyRulesPayload(res);
    showRuleToast(enabled ? "已啟用自訂規則。" : "已停用自訂規則。");
    await previewCurrentRules(null, "規則狀態已變更 · 過往交易影響預覽", true);
  } catch (err) {
    setRuleFormError(`連線失敗：${err}`);
  }
}

async function deleteCustomRule(id) {
  if (!IS_EDITABLE) {
    setRuleFormError("目前為離線檢視模式；請改以 web.dashboard_server 開啟。");
    return;
  }
  if (!confirm("確定要刪除此自訂規則嗎？")) return;
  try {
    const resp = await fetch("/api/rules/custom/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ id: Number(id) }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      setRuleFormError(res.error || "刪除自訂規則失敗。");
      return;
    }
    if (editingCustomRuleId === Number(id)) cancelCustomRuleEdit();
    applyRulesPayload(res);
    showRuleToast("已刪除自訂規則。");
    await previewCurrentRules(null, "規則已刪除 · 過往交易影響預覽", true);
  } catch (err) {
    setRuleFormError(`連線失敗：${err}`);
  }
}

async function toggleBuiltinRule(ruleKey, enabled) {
  if (!IS_EDITABLE) {
    setRuleFormError("目前為離線檢視模式；請改以 web.dashboard_server 開啟。");
    return;
  }
  try {
    const resp = await fetch("/api/rules/builtin/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ rule_key: ruleKey, enabled: Boolean(enabled) }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      setRuleFormError(res.error || "更新內建規則狀態失敗。");
      return;
    }
    applyRulesPayload(res);
    showRuleToast(enabled ? "已啟用內建規則。" : "已停用內建規則（仍保留於 Python 程式碼中）。");
    await previewCurrentRules(null, "內建規則狀態已變更 · 過往交易影響預覽", true);
  } catch (err) {
    setRuleFormError(`連線失敗：${err}`);
  }
}

function closeRulePreviewModal() {
  const modal = document.getElementById("rulePreviewModal");
  if (modal) modal.hidden = true;
}

async function previewPendingCustomRule() {
  if (!IS_EDITABLE) {
    setRuleFormError("目前為離線檢視模式；請改以 web.dashboard_server 開啟。");
    return;
  }
  const keyword = (document.getElementById("customRuleKeyword")?.value || "").trim();
  const category = (document.getElementById("customRuleCategory")?.value || "").trim();
  const priority = Number(document.getElementById("customRulePriority")?.value || 15);
  if (!keyword || !category) {
    setRuleFormError("請先填寫關鍵字與套用分類再進行預覽。");
    return;
  }
  setRuleFormError("");
  const pending = { type: "custom_save", keyword, category, priority };
  if (editingCustomRuleId !== null) pending.id = editingCustomRuleId;
  await previewCurrentRules(pending, "試算預覽（尚未儲存此表單規則）", false);
}

async function previewCurrentRules(pendingAction = null, titleText = "規則套用影響預覽", allowApply = true) {
  if (!IS_EDITABLE) {
    setRuleFormError("目前為離線檢視模式；請改以 web.dashboard_server 開啟。");
    return;
  }
  try {
    const resp = await fetch("/api/rules/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify(pendingAction ? { pending_action: pendingAction } : {}),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      setRuleFormError(res.error || "產生預覽失敗。");
      return;
    }
    const p = res.preview || {};
    const titleEl = document.getElementById("rulePreviewTitle");
    const sumEl = document.getElementById("rulePreviewSummary");
    const noteEl = document.getElementById("rulePreviewNote");
    const bodyEl = document.getElementById("rulePreviewBody");
    const applyBtn = document.getElementById("rulePreviewApplyBtn");

    if (titleEl) titleEl.textContent = titleText;
    if (sumEl) {
      sumEl.innerHTML = [
        `<span class="summary-chip">檢查 ${p.total_checked || 0} 筆</span>`,
        `<span class="summary-chip ${p.changed_count ? "expense-text" : "muted"}">將變更 ${p.changed_count || 0} 筆</span>`,
        `<span class="summary-chip muted">略過手動覆寫 ${p.skipped_manual || 0} 筆</span>`,
      ].join("");
    }
    if (noteEl) {
      noteEl.textContent = p.changed_count
        ? `以下顯示即將變更分類的交易${p.truncated ? "（僅顯示前 200 筆）" : ""}；未來新同步的交易亦會自動套用目前啟用中的規則。`
        : "目前所有未手動覆寫的過往交易分類皆已符合現行規則，無需變更。";
    }
    if (bodyEl) {
      const changes = p.changes || [];
      bodyEl.innerHTML = changes.length
        ? changes.map(c => `<tr>
            <td class="muted nowrap">${esc(fmtTime(c.tx_datetime))}</td>
            <td><div class="cell-primary">${esc(c.merchant_name || "—")}</div><div class="cell-sub mono">${esc(c.raw_description || "")}</div></td>
            <td class="right nowrap">${fmtMoney(c.amount, true)}</td>
            <td class="nowrap"><span class="badge neutral">${esc(c.old_category)}</span></td>
            <td class="nowrap"><span class="badge info">${esc(c.new_category)}</span></td>
          </tr>`).join("")
        : '<tr><td colspan="5" class="empty-row">沒有會變動的交易紀錄</td></tr>';
    }
    if (applyBtn) {
      applyBtn.hidden = !allowApply;
      applyBtn.disabled = !p.changed_count;
    }
    const modal = document.getElementById("rulePreviewModal");
    if (modal) modal.hidden = false;
  } catch (err) {
    setRuleFormError(`預覽連線失敗：${err}`);
  }
}

async function applyRulesToPast() {
  if (!IS_EDITABLE) {
    setRuleFormError("目前為離線檢視模式；請改以 web.dashboard_server 開啟。");
    return;
  }
  try {
    const resp = await fetch("/api/rules/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({}),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      setRuleFormError(res.error || "套用規則失敗。");
      return;
    }
    const r = res.result || {};
    if (res.data) applyDashboardData(res.data);
    closeRulePreviewModal();
    renderCurrentView();
    showRuleToast(`已套用至過往交易：更新 ${r.updated_count || 0} 筆（共檢查 ${r.total_checked || 0} 筆，略過手動覆寫 ${r.skipped_manual || 0} 筆）。未來新交易亦將自動套用。`);
  } catch (err) {
    setRuleFormError(`套用連線失敗：${err}`);
  }
}

function populateFilterOptions() {
  const insts = Array.from(new Set(ACCOUNTS_DATA.map(a => a.institution_name).filter(Boolean))).sort();
  for (const id of ["instFilter", "rawInstFilter"]) {
    const sel = document.getElementById(id);
    if (!sel) continue;
    const prev = sel.value;
    sel.innerHTML = '<option value="">全部機構</option>' + insts.map(i => `<option value="${esc(i)}">${esc(i)}</option>`).join("");
    sel.value = prev;
  }
  updateAccountSelect("accountFilter", document.getElementById("instFilter")?.value || "");
  updateAccountSelect("rawAccountFilter", document.getElementById("rawInstFilter")?.value || "");
}

function updateAccountSelect(selectId, instFilterVal) {
  const sel = document.getElementById(selectId);
  if (!sel) return;
  const prev = sel.value;
  const filtered = ACCOUNTS_DATA.filter(a => !instFilterVal || a.institution_name === instFilterVal);
  sel.innerHTML = '<option value="">全部帳戶</option>' + filtered.map(a =>
    `<option value="${esc(a.id)}">${esc(a.institution_name)} · ${esc(a.alias || a.account_label)}</option>`
  ).join("");
  if (filtered.some(a => String(a.id) === String(prev))) sel.value = prev;
}

function onInstFilterChange() {
  updateAccountSelect("accountFilter", document.getElementById("instFilter")?.value || "");
  renderRows();
}

function resetTxFilters() {
  for (const id of ["searchInput", "instFilter", "accountFilter", "categoryFilter", "directionFilter", "dateFromFilter", "dateToFilter"]) {
    const el = document.getElementById(id);
    if (el) el.value = "";
  }
  updateAccountSelect("accountFilter", "");
  setTxViewTab("all");
}

function switchPageView() {
  const views = {
    overview: "view-overview",
    accounts: "view-accounts",
    account_detail: "view-account-detail",
    transactions: "view-transactions",
    raw: "view-raw",
    rules: "view-rules",
    naming: "view-naming",
    vault: "view-vault",
  };
  for (const [key, id] of Object.entries(views)) {
    const el = document.getElementById(id);
    if (!el) continue;
    el.hidden = key !== ACTIVE_PAGE;
  }
  document.querySelectorAll(".nav-tab").forEach(a => {
    const navKey = a.getAttribute("data-nav");
    const isActive = navKey === ACTIVE_PAGE || (ACTIVE_PAGE === "account_detail" && navKey === "accounts");
    a.classList.toggle("active", isActive);
  });
  renderCurrentView();
}

function renderCurrentView() {
  const cntEl = document.getElementById("overviewAccountCount");
  if (cntEl) cntEl.textContent = String(ACCOUNTS_DATA.length);
  if (ACTIVE_PAGE === "overview") renderAccountsCards("overviewAccountsGrid", { grouped: false });
  else if (ACTIVE_PAGE === "accounts") renderAccountsCards("accountsGrid", { grouped: true });
  else if (ACTIVE_PAGE === "account_detail") renderAccountDetail();
  else if (ACTIVE_PAGE === "transactions") renderRows();
  else if (ACTIVE_PAGE === "raw") renderRawPage();
  else if (ACTIVE_PAGE === "rules") renderRulesPage();
  else if (ACTIVE_PAGE === "naming") {
    populateBankDatalists();
    populateOwnAccountSourceSelect();
    renderBankAliases();
    if (ACTIVE_NAMING_TAB === "own") loadAndRenderOwnAccounts();
  }
}

let OWN_ACCOUNTS_CACHE = [];

async function renameSyncedOwnAccount(accountId, currentAlias) {
  const nextAlias = prompt("請輸入新的帳戶顯示名稱：", currentAlias || "");
  if (nextAlias === null) return;
  const trimmed = nextAlias.trim();
  if (!trimmed) {
    alert("帳戶名稱不可為空。");
    return;
  }
  try {
    const res = await fetch("/api/accounts/rename", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ account_id: Number(accountId), alias: trimmed }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "修改名稱失敗");
    if (data.data) applyDashboardData(data.data);
    if (data.bank_data) BANK_DATA = data.bank_data;
    await loadAndRenderOwnAccounts();
    renderCurrentView();
  } catch (err) {
    alert(err.message || "修改名稱失敗");
  }
}

function renderOwnAccountsTables(synced, custom, badgeHtml) {
  const badgeEl = document.getElementById("ownAccountsVaultBadge");
  const syncedBody = document.getElementById("syncedOwnAccountsBody");
  const manualBody = document.getElementById("manualOwnAccountsBody");
  if (!syncedBody || !manualBody) return;

  if (badgeEl && badgeHtml) badgeEl.innerHTML = badgeHtml;

  const sortByBankAcct = (a, b, acctKeyA, acctKeyB) => {
    const ba = String(a.bank_code || "ZZZ");
    const bb = String(b.bank_code || "ZZZ");
    if (ba !== bb) return ba.localeCompare(bb);
    return String(acctKeyA || "").localeCompare(String(acctKeyB || ""));
  };
  const sortedSynced = [...synced].sort((a, b) =>
    sortByBankAcct(a, b, a.full_account_no || a.masked_no, b.full_account_no || b.masked_no)
  );
  const sortedCustom = [...custom].sort((a, b) =>
    sortByBankAcct(a, b, a.account_pattern, b.account_pattern)
  );

  if (!sortedSynced.length) {
    syncedBody.innerHTML = `<tr><td colspan="7" class="empty-cell">尚無已同步的銀行帳戶。</td></tr>`;
  } else {
    syncedBody.innerHTML = sortedSynced.map(acc => {
      const acctDisplay = acc.full_account_no
        ? `<span class="mono">${esc(acc.full_account_no)}</span>`
        : `<span class="mono muted">${esc(acc.masked_no || "—")}</span>`;
      const safeAliasAttr = JSON.stringify(String(acc.alias || "")).replace(/"/g, "&quot;");
      return `<tr>
        <td class="mono">${esc(acc.bank_code || "—")}</td>
        <td>${esc(acc.bank_name || "—")}</td>
        <td>${acctDisplay}</td>
        <td>${esc(acc.alias || "—")}</td>
        <td class="center">${esc(acc.currency || "TWD")}</td>
        <td><span class="badge">${esc(acc.default_category || "帳戶互轉")}</span></td>
        <td class="center" style="white-space:nowrap;">
          <button type="button" class="mini-btn" onclick="renameSyncedOwnAccount(${Number(acc.account_id)}, ${safeAliasAttr})">編輯名稱</button>
        </td>
      </tr>`;
    }).join("");
  }

  OWN_ACCOUNTS_CACHE = sortedCustom;
  if (!sortedCustom.length) {
    manualBody.innerHTML = `<tr><td colspan="6" class="empty-cell">尚未手動新增額外的本人帳號。</td></tr>`;
  } else {
    manualBody.innerHTML = sortedCustom.map(a => `<tr>
      <td class="mono">${esc(a.bank_code || "不限")}</td>
      <td class="mono">${esc(a.account_pattern || "")}</td>
      <td>${esc(a.alias || "")}</td>
      <td><span class="badge">${esc(a.default_category || "帳戶互轉")}</span></td>
      <td>${esc(a.note || "")}</td>
      <td class="center" style="white-space:nowrap;">
        <button type="button" class="mini-btn" onclick="prefillManualOwnAccount(${Number(a.id)})">編輯</button>
        <button type="button" class="mini-btn danger" onclick="deleteBankCounterpartyAlias(${Number(a.id)})">刪除</button>
      </td>
    </tr>`).join("");
  }
}

async function loadAndRenderOwnAccounts() {
  const syncedBody = document.getElementById("syncedOwnAccountsBody");
  const manualBody = document.getElementById("manualOwnAccountsBody");
  if (!syncedBody || !manualBody) return;

  try {
    const res = await fetch("/api/own-accounts");
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "無法載入本人帳號資料");

    const syncedList = Array.isArray(data.synced_accounts) ? data.synced_accounts : [];
    const matchedCnt = Number.isFinite(data.matched_full_count)
      ? Number(data.matched_full_count)
      : syncedList.filter(a => Boolean(a.full_account_no)).length;
    const badgeHtml = !data.vault_unlocked
      ? `<span class="chip muted">保險箱未解鎖（顯示遮罩帳號）</span>`
      : (matchedCnt > 0
          ? `<span class="chip">保險箱已解鎖（已比對 ${matchedCnt} / ${syncedList.length} 筆全碼）</span>`
          : `<span class="chip muted">保險箱已解鎖，但尚未存有銀行帳號全碼（顯示遮罩帳號）</span>`);
    renderOwnAccountsTables(
      syncedList,
      Array.isArray(data.custom_own_accounts) ? data.custom_own_accounts : [],
      badgeHtml
    );
  } catch (err) {
    // 若伺服器尚未重啟（404 找不到資源），先以頁面已載入的帳戶與對照資料顯示
    const fallbackSynced = (ACCOUNTS_DATA || [])
      .filter(acc => String(acc.institution_group || "") === "銀行" || ["bank", "savings"].includes(String(acc.account_type || "")))
      .map(acc => ({
        account_id: acc.id,
        bank_code: String(acc.institution_code || ""),
        bank_name: String(acc.institution_name || ""),
        alias: String(acc.alias || ""),
        masked_no: String(acc.masked_no || ""),
        full_account_no: "",
        currency: String(acc.currency || "TWD"),
        default_category: "帳戶互轉",
      }));
    const fallbackCustom = ((BANK_DATA && BANK_DATA.aliases) || []).filter(a => a.is_own_account);
    const badgeHtml = `<span class="chip muted">請重啟伺服器以載入保險箱完整帳號（目前顯示遮罩帳號）</span>`;
    renderOwnAccountsTables(fallbackSynced, fallbackCustom, badgeHtml);
  }
}

function prefillManualOwnAccount(id) {
  const row = OWN_ACCOUNTS_CACHE.find(x => Number(x.id) === Number(id));
  if (!row) return;
  const codeEl = document.getElementById("manualOwnBankCode");
  const patEl = document.getElementById("manualOwnPattern");
  const nameEl = document.getElementById("manualOwnName");
  const catEl = document.getElementById("manualOwnCategory");
  const noteEl = document.getElementById("manualOwnNote");
  if (codeEl) codeEl.value = row.bank_code || "";
  if (patEl) patEl.value = row.account_pattern || "";
  if (nameEl) nameEl.value = row.alias || "";
  if (catEl) catEl.value = row.default_category || "帳戶互轉";
  if (noteEl) noteEl.value = row.note || "";
  if (nameEl) nameEl.focus();
}

async function saveManualOwnAccount() {
  const errEl = document.getElementById("manualOwnError");
  const showErr = msg => {
    if (!errEl) return;
    errEl.textContent = msg;
    errEl.hidden = !msg;
  };
  showErr("");

  const bankCode = (document.getElementById("manualOwnBankCode")?.value || "").trim();
  const pattern = (document.getElementById("manualOwnPattern")?.value || "").trim();
  const alias = (document.getElementById("manualOwnName")?.value || "").trim();
  const category = (document.getElementById("manualOwnCategory")?.value || "帳戶互轉").trim() || "帳戶互轉";
  const note = (document.getElementById("manualOwnNote")?.value || "").trim();

  if (!pattern || !alias) {
    showErr("請輸入帳號／模糊樣式與帳戶顯示名稱。");
    return;
  }

  try {
    const res = await fetch("/api/bank/counterparties/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({
        bank_code: bankCode,
        account_pattern: pattern,
        alias,
        default_category: category,
        note,
        is_own_account: true,
      }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "儲存失敗");

    if (data.bank) {
      BANK_DATA = data.bank;
      if (typeof renderBankAliases === "function") renderBankAliases();
    }
    const patEl = document.getElementById("manualOwnPattern");
    const nameEl = document.getElementById("manualOwnName");
    const noteEl = document.getElementById("manualOwnNote");
    if (patEl) patEl.value = "";
    if (nameEl) nameEl.value = "";
    if (noteEl) noteEl.value = "";
    await loadAndRenderOwnAccounts();
  } catch (err) {
    showErr(err.message || "儲存失敗");
  }
}

function navigateOffline(page, accountId = null) {
  ACTIVE_PAGE = page;
  SELECTED_ACCOUNT_ID = accountId;
  switchPageView();
}

function populateEditCategories(selected) {
  const sel = document.getElementById("editCategoryInput");
  sel.innerHTML = ALL_CATEGORIES.map(c =>
    `<option value="${esc(c)}" ${c === selected ? "selected" : ""}>${esc(c)}</option>`
  ).join("");
}

function renderDynamicEditFields(tx, mode) {
  const box = document.getElementById("editDynamicFields");
  const hint = document.getElementById("editTypeHint");
  const instName = String(tx.institution_name || "");

  if (mode === "bus") {
    const srcNote = /iPASS|一卡通/i.test(instName)
      ? `原始站序：${tx.raw_route_station || "—"}`
      : `原始路線：${tx.raw_route_station || "—"}`;
    hint.innerHTML = `公車／客運編輯模式（${esc(srcNote)}）。原始摘要僅供檢視，不開放編輯。`;
    box.innerHTML = `
      <label class="form-field"><span>客運公司</span><input id="editOperatorInput" type="text" value="${esc(tx.transit_operator || tx.raw_operator || "")}" /></label>
      <label class="form-field"><span>路線別</span><input id="editBusRouteInput" type="text" placeholder="例如：綠幹線、2路" value="${esc(tx.bus_route || "")}" /></label>
      <div class="two-col-fields">
        <label class="form-field"><span>上車站點</span><input id="editBoardingStopInput" type="text" value="${esc(tx.boarding_stop || "")}" /></label>
        <label class="form-field"><span>下車站點</span><input id="editAlightingStopInput" type="text" value="${esc(tx.alighting_stop || "")}" /></label>
      </div>
    `;
    return;
  }

  if (mode === "youbike") {
    hint.innerHTML = `YouBike 編輯模式（營運區：${esc(tx.youbike_region || "—")} · 車種：${esc(tx.youbike_vehicle_type || "—")} · 還車站代碼：${esc(tx.youbike_station_code || "—")}）。`;
    box.innerHTML = `
      <label class="form-field"><span>還車站名稱（別名）</span><input id="editYouBikeAliasInput" type="text" placeholder="例如：成功大學光復校區" value="${esc(tx.youbike_return_alias || tx.youbike_station_alias || "")}" /></label>
      <label class="form-field"><span>借車站（選填，原始資料僅提供還車站）</span><input id="editBoardingStopInput" type="text" value="${esc(tx.boarding_stop || "")}" /></label>
    `;
    return;
  }

  if (mode === "rail") {
    hint.textContent = "鐵路／捷運編輯模式：可修改營運公司與進出站名稱，原始摘要僅供檢視。";
    box.innerHTML = `
      <label class="form-field"><span>營運公司</span><input id="editOperatorInput" type="text" value="${esc(tx.transit_operator || tx.raw_operator || "")}" /></label>
      <div class="two-col-fields">
        <label class="form-field"><span>進站</span><input id="editBoardingStopInput" type="text" value="${esc(tx.boarding_stop || "")}" /></label>
        <label class="form-field"><span>出站</span><input id="editAlightingStopInput" type="text" value="${esc(tx.alighting_stop || tx.raw_route_station || "")}" /></label>
      </div>
    `;
    return;
  }

  hint.textContent = "一般商店／據點編輯模式：可修改商店名稱與據點，金額、餘額與原始摘要不開放編輯。";
  box.innerHTML = `
    <label class="form-field"><span>商店／公司名稱</span><input id="editMerchantInput" type="text" value="${esc(tx.effective_merchant || "")}" /></label>
    <label class="form-field"><span>分店／據點</span><input id="editBranchInput" type="text" placeholder="例如：004440 或門市名稱" value="${esc(tx.branch_name || tx.raw_route_station || "")}" /></label>
  `;
}

function openEditModalById(txId) {
  const tx = findTxById(txId, ACTIVE_PAGE === "account_detail" ? getAccountDetailRows() : getFiltered());
  if (!tx) return;
  currentEditingTx = tx;
  currentEditMode = detectTxMode(tx);

  document.getElementById("editReadonlyTime").textContent = fmtTime(tx.tx_datetime);
  document.getElementById("editReadonlyAmount").textContent = fmtMoney(tx.amount, true);
  document.getElementById("editReadonlyBalance").textContent = fmtMoney(tx.balance_after, false);
  document.getElementById("editReadonlySummary").textContent = tx.raw_description || "—";

  renderDynamicEditFields(tx, currentEditMode);
  const txTypeEl = document.getElementById("editTxTypeInput");
  txTypeEl.value = tx.effective_tx_type || tx.tx_type || "";
  txTypeEl.disabled = Boolean(tx.is_merged_trip);
  txTypeEl.title = tx.is_merged_trip ? "合併行程之交易類別由起迄兩筆自動組合，解除後各自保留原類別" : "";
  populateEditCategories(tx.category);
  const userNoteEl = document.getElementById("editUserNoteInput");
  if (userNoteEl) userNoteEl.value = tx.user_note || "";

  const errEl = document.getElementById("editError");
  if (!IS_EDITABLE) {
    errEl.hidden = false;
    errEl.textContent = "目前為離線檢視模式；若要儲存編輯至資料庫，請執行 py -3.14 -m web.dashboard_server。";
  } else {
    errEl.hidden = true;
    errEl.textContent = "";
  }
  document.getElementById("editModal").hidden = false;
}

function closeEditModal() {
  document.getElementById("editModal").hidden = true;
  currentEditingTx = null;
}

async function saveEdit() {
  if (!currentEditingTx) return;
  const errEl = document.getElementById("editError");
  if (!IS_EDITABLE) {
    errEl.hidden = false;
    errEl.textContent = "離線 HTML 無法寫回資料庫，請改以 py -3.14 -m web.dashboard_server 開啟。";
    return;
  }

  const structured_meta = {};
  let merchant_name = null;
  if (currentEditMode === "bus") {
    structured_meta.operator_override = document.getElementById("editOperatorInput").value;
    structured_meta.bus_route = document.getElementById("editBusRouteInput").value;
    structured_meta.boarding_stop = document.getElementById("editBoardingStopInput").value;
    structured_meta.alighting_stop = document.getElementById("editAlightingStopInput").value;
  } else if (currentEditMode === "youbike") {
    structured_meta.youbike_return_alias = document.getElementById("editYouBikeAliasInput").value;
    structured_meta.boarding_stop = document.getElementById("editBoardingStopInput").value;
  } else if (currentEditMode === "rail") {
    structured_meta.operator_override = document.getElementById("editOperatorInput").value;
    structured_meta.boarding_stop = document.getElementById("editBoardingStopInput").value;
    structured_meta.alighting_stop = document.getElementById("editAlightingStopInput").value;
  } else {
    merchant_name = document.getElementById("editMerchantInput").value;
    structured_meta.branch_name = document.getElementById("editBranchInput").value;
  }
  const userNoteEl = document.getElementById("editUserNoteInput");
  if (userNoteEl) structured_meta.user_note = userNoteEl.value;

  const payload = {
    tx_id: currentEditingTx.id,
    category: document.getElementById("editCategoryInput").value,
    structured_meta,
  };
  if (currentEditingTx.is_merged_trip && currentEditingTx.trip_info) {
    payload.is_merged_trip = true;
    payload.entry_tx_id = currentEditingTx.trip_info.entry_tx_id;
    payload.exit_tx_id = currentEditingTx.trip_info.exit_tx_id;
  } else {
    payload.tx_type = document.getElementById("editTxTypeInput").value;
  }
  if (merchant_name !== null) payload.merchant_name = merchant_name;

  try {
    const resp = await fetch("/api/transactions/edit", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify(payload),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      errEl.hidden = false;
      errEl.textContent = res.error || "儲存失敗。";
      return;
    }
    applyDashboardData(res.data);
    closeEditModal();
    renderCurrentView();
    if (res.result && res.result.youbike_alias_applied) {
      const info = res.result.youbike_alias_applied;
      showTripToast(`已自動套用 YouBike ${info.station_code} →「${info.alias}」至所有相同代碼交易。`, false);
    }
  } catch (err) {
    errEl.hidden = false;
    errEl.textContent = `連線失敗：${err}`;
  }
}

const FIELD_LABELS = {
  merchant_name: "商店名稱",
  tx_type: "交易類別",
  category: "消費分類",
  operator_override: "營運／客運公司",
  bus_route: "公車路線別",
  boarding_stop: "進站／上車站點",
  alighting_stop: "出站／下車站點",
  youbike_return_alias: "YouBike 還車站別名",
  branch_name: "分店／據點",
};

function openRawModalById(txId) {
  const tx = findTxById(txId, ACTIVE_PAGE === "account_detail" ? getAccountDetailRows() : getFiltered());
  if (!tx) return;

  const banner = document.getElementById("rawTripBanner");
  if (tx.is_merged_trip && tx.trip_info) {
    const ti = tx.trip_info;
    const times = formatTripEndpoints(ti.entry_time, ti.exit_time);
    const entryText = formatTripPoint(ti.entry_station, times.entry);
    const exitText = formatTripPoint(ti.exit_station, times.exit);
    banner.hidden = false;
    banner.innerHTML = `<strong>${ti.is_manual_link ? "手動連結行程" : "自動合併行程"}</strong>：進站 ${entryText} → 出站 ${exitText}，旅程時間 <strong>${esc(ti.duration_text)}</strong>`;
  } else {
    banner.hidden = true;
    banner.innerHTML = "";
  }

  const snaps = tx.raw_snapshots || [];
  document.getElementById("rawSnapshotsContainer").innerHTML = snaps.length
    ? `<table class="sub-table">
        <thead><tr><th>唯一代碼 / 序號</th><th>同步時間</th><th>原始時間</th><th>原始摘要</th></tr></thead>
        <tbody>
          ${snaps.map(s => `<tr>
            <td class="nowrap">${formatUniqueCode(s)}</td>
            <td class="muted nowrap">${esc(fmtTime(s.synced_at || s.created_at || "—"))}</td>
            <td class="nowrap">${esc(fmtTime(s.tx_datetime))}</td>
            <td class="mono">${esc(s.raw_description || "—")}</td>
          </tr>`).join("")}
        </tbody>
      </table>`
    : '<div class="muted">無原始同步資料。</div>';

  const hist = tx.edit_history || [];
  document.getElementById("editHistoryContainer").innerHTML = hist.length
    ? `<table class="sub-table">
        <thead><tr><th>時間</th><th>欄位</th><th>原值</th><th>新值</th></tr></thead>
        <tbody>
          ${hist.map(h => `<tr>
            <td class="muted nowrap">${esc(fmtTime(h.edited_at))}</td>
            <td class="nowrap">${esc(FIELD_LABELS[h.field_name] || h.field_name)}</td>
            <td>${esc(h.old_value ?? "—")}</td>
            <td><strong>${esc(h.new_value ?? "—")}</strong></td>
          </tr>`).join("")}
        </tbody>
      </table>`
    : '<div class="muted">尚無手動編輯紀錄。</div>';

  document.getElementById("rawModal").hidden = false;
}

function closeRawModal() {
  document.getElementById("rawModal").hidden = true;
}

async function generateCodeMap() {
  if (!IS_EDITABLE) {
    alert("請改以 py -3.14 -m web.dashboard_server 開啟後再產生對照表。");
    return;
  }
  try {
    const resp = await fetch("/api/code-map/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({}),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      alert(res.error || "產生對照表失敗。");
      return;
    }
    const r = res.result || {};
    applyDashboardData(res.data);
    renderCurrentView();
    showTripToast(`已更新對照表 ${r.path || "data/code_map.json"}（YouBike ${r.youbike_count || 0} 筆）。`, false);
  } catch (err) {
    alert(`連線失敗：${err}`);
  }
}

function exportCSV() {
  const rows = ACTIVE_PAGE === "account_detail" ? getAccountDetailRows() : getFiltered();
  const headers = ["交易時間", "來源機構", "帳戶別", "分類", "交易類別", "商店/公司", "公車路線", "路線/站點", "金額", "同步時間", "唯一代碼"];
  const lines = [headers.join(",")];
  for (const tx of rows) {
    const cols = [
      fmtTime(tx.tx_datetime),
      tx.institution_name || "",
      tx.account_label || "",
      tx.category || "",
      tx.effective_tx_type || tx.tx_type || "",
      tx.transit_operator || tx.effective_merchant || "",
      tx.bus_route || "",
      tx.transit_route_station || "",
      tx.amount ?? "",
      fmtTime(tx.synced_at || tx.created_at || ""),
      tx.dedup_hash || `#${tx.id}`,
    ].map(v => `"${String(v).replace(/"/g, '""')}"`);
    lines.push(cols.join(","));
  }
  const blob = new Blob(["\uFEFF" + lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "bank_collector_transactions.csv";
  a.click();
  URL.revokeObjectURL(url);
}

// 離線開啟 file:// 時將導覽切換改為前端切換
if (IS_FILE_PROTOCOL) {
  document.querySelectorAll("[data-nav]").forEach(a => {
    a.addEventListener("click", ev => {
      ev.preventDefault();
      navigateOffline(a.getAttribute("data-nav"));
    });
  });
}

async function refreshDashboardAfterUnlock() {
  try {
    const resp = await fetch("/api/dashboard");
    const res = await resp.json();
    if (resp.ok && res.ok && res.data) {
      applyDashboardData(res.data);
    }
  } catch (_err) {
    // 保留既有資料避免畫面空白
  }
  renderCurrentView();
  if (ACTIVE_PAGE === "own_accounts" || (ACTIVE_PAGE === "naming" && ACTIVE_NAMING_TAB === "own")) {
    loadAndRenderOwnAccounts();
  }
}

async function checkVaultLoginGate() {
  const gate = document.getElementById("vaultLoginGate");
  if (!gate || !IS_EDITABLE || IS_FILE_PROTOCOL) return;
  try {
    const resp = await fetch("/api/status");
    const status = await resp.json();
    if (resp.ok && status && status.unlocked) {
      gate.hidden = true;
      document.body.classList.remove("login-locked");
      await refreshDashboardAfterUnlock();
    } else {
      document.body.classList.add("login-locked");
      gate.hidden = false;
      const pw = document.getElementById("loginGatePassword");
      if (pw) pw.focus();
    }
  } catch (_err) {
    document.body.classList.add("login-locked");
    gate.hidden = false;
  }
}

async function submitVaultLoginGate(ev) {
  if (ev) ev.preventDefault();
  const pwInput = document.getElementById("loginGatePassword");
  const errEl = document.getElementById("loginGateError");
  const btn = document.getElementById("loginGateSubmitBtn");
  const password = pwInput ? pwInput.value : "";
  if (errEl) {
    errEl.textContent = "";
    errEl.hidden = true;
  }
  if (!password) return;
  if (btn) btn.disabled = true;
  try {
    const resp = await fetch("/api/unlock", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify({ password }),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      if (errEl) {
        errEl.textContent = res.error || "主密碼錯誤，請再試一次。";
        errEl.hidden = false;
      }
      if (pwInput) {
        pwInput.select();
        pwInput.focus();
      }
      return;
    }
    if (pwInput) pwInput.value = "";
    const gate = document.getElementById("vaultLoginGate");
    if (gate) gate.hidden = true;
    document.body.classList.remove("login-locked");
    await refreshDashboardAfterUnlock();
  } catch (err) {
    if (errEl) {
      errEl.textContent = `連線失敗：${err}`;
      errEl.hidden = false;
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

populateFilterOptions();
populateCustomRuleCategories();
updateUndoTripButton();
switchPageView();
checkVaultLoginGate();
