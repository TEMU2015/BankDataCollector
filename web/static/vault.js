const __VAULT_CONFIG__ = JSON.parse(document.getElementById("vault-config").textContent);
const CSRF = __VAULT_CONFIG__.csrf;
const CATALOG = __VAULT_CONFIG__.catalog;
const INST_MAP = Object.fromEntries(CATALOG.map(item => [item.storage_key, item]));
let vaultExists = true;
let savedAccounts = [];
let editingTarget = null;
const revealedMap = {}; // key: inst::acct -> { field: plaintext }

function showMsg(text, kind = "ok") {
  const box = document.getElementById("alertBox");
  box.textContent = text;
  box.className = `msg ${kind}`;
}

function clearMsg() {
  const box = document.getElementById("alertBox");
  box.className = "msg";
  box.textContent = "";
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

function acctKey(inst, acct) {
  return `${inst}::${acct || "default"}`;
}

function currentAccountLabel() {
  const raw = document.getElementById("accountLabel").value.trim();
  return raw || "default";
}

function findExistingAccount(instKey, acctLabel) {
  return savedAccounts.find(a => a.institution === instKey && a.account_label === acctLabel);
}

async function api(path, options = {}) {
  const headers = Object.assign({ "Content-Type": "application/json", "X-CSRF-Token": CSRF }, options.headers || {});
  const resp = await fetch(path, Object.assign({}, options, { headers }));
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `請求失敗 (${resp.status})`);
  return data;
}

function populateSelect(filterText = "") {
  const select = document.getElementById("instSelect");
  const prevValue = select.value;
  const kw = filterText.trim().toLowerCase();
  const filtered = kw
    ? CATALOG.filter(item =>
        item.code.toLowerCase().includes(kw) ||
        item.name.toLowerCase().includes(kw) ||
        item.group.toLowerCase().includes(kw)
      )
    : CATALOG;

  const groups = [];
  const byGroup = {};
  for (const item of filtered) {
    if (!byGroup[item.group]) {
      byGroup[item.group] = [];
      groups.push(item.group);
    }
    byGroup[item.group].push(item);
  }

  if (!filtered.length) {
    select.innerHTML = '<option value="">找不到符合條件的機構</option>';
    renderDynamicFields();
    return;
  }

  select.innerHTML = groups.map(g =>
    `<optgroup label="${esc(g)}">` +
    byGroup[g].map(item =>
      `<option value="${esc(item.storage_key)}">${esc(item.display_label)}</option>`
    ).join("") +
    `</optgroup>`
  ).join("");

  if (prevValue && filtered.some(i => i.storage_key === prevValue)) {
    select.value = prevValue;
  }
  renderDynamicFields();
}

function filterInstitutions() {
  populateSelect(document.getElementById("instSearch").value);
}

function renderDynamicFields() {
  const key = document.getElementById("instSelect").value;
  const inst = INST_MAP[key];
  const acctLabel = currentAccountLabel();
  const metaBox = document.getElementById("instMeta");
  const grid = document.getElementById("dynamicFields");

  if (!inst) {
    metaBox.textContent = "請先選擇有效機構。";
    grid.innerHTML = "";
    return;
  }

  const isEditingSameInst = editingTarget && editingTarget.institution === inst.storage_key;
  const lookupLabel = isEditingSameInst ? editingTarget.account_label : acctLabel;
  const existing = findExistingAccount(inst.storage_key, lookupLabel);
  const reqLabels = inst.fields.map(f => f.label).join("、");
  let metaHtml = `<span class="badge">${esc(inst.group)}</span> <strong style="margin-left:6px;">${esc(inst.display_label)}</strong> <span class="badge tag" style="margin-left:4px;">標籤：${esc(acctLabel)}</span> · 需輸入：<strong>${esc(reqLabels)}</strong>`;
  if (isEditingSameInst) {
    const renameNote = acctLabel !== editingTarget.account_label
      ? ` → 將重新命名為「${esc(acctLabel)}」`
      : "（可直接修改上方標籤重新命名）";
    metaHtml += ` <span class="badge saved" style="margin-left:4px;">編輯「${esc(editingTarget.account_label)}」${renameNote}</span>`;
  } else if (existing) {
    metaHtml += ` <span class="badge saved" style="margin-left:4px;">更新既有資料</span>`;
  } else {
    metaHtml += ` <span class="badge" style="margin-left:4px;">新增一筆</span>`;
  }
  if (inst.note) {
    metaHtml += `<div class="hint" style="margin-top:4px;">備註：${esc(inst.note)}</div>`;
  }
  metaBox.innerHTML = metaHtml;

  grid.innerHTML = inst.fields.map(f => {
    const inputId = `fld_${f.key}`;
    const savedObj = existing && existing.fields ? existing.fields[f.key] : null;
    const badge = savedObj
      ? `<span class="badge saved">已存：${esc(savedObj.masked)}</span>`
      : '<span class="badge">必填</span>';
    const maxAttr = f.max_length ? `maxlength="${f.max_length}"` : "";
    const hintHtml = f.hint ? `<div class="hint">${esc(f.hint)}</div>` : (savedObj ? '<div class="hint">留空可保留原值</div>' : "");
    return `<div>
      <div class="label-row">
        <label for="${esc(inputId)}">${esc(f.label)}</label>
        ${badge}
      </div>
      <div class="pw-wrap">
        <input id="${esc(inputId)}" data-field="${esc(f.key)}" type="${esc(f.input_type || 'password')}" placeholder="${esc(f.placeholder || '')}" autocomplete="off" ${maxAttr} />
        <button type="button" class="sm" onclick="toggleFieldPw('${esc(inputId)}')">顯示</button>
      </div>
      ${hintHtml}
    </div>`;
  }).join("");
}

function toggleFieldPw(inputId) {
  const el = document.getElementById(inputId);
  if (el) el.type = el.type === "password" ? "text" : "password";
}

function clearFieldInputs() {
  document.querySelectorAll("#dynamicFields input").forEach(el => {
    el.value = "";
    el.type = "password";
  });
}

function cancelEdit() {
  editingTarget = null;
  document.getElementById("accountLabel").value = "";
  document.getElementById("cancelEditBtn").classList.add("hidden");
  clearFieldInputs();
  renderDynamicFields();
}

async function refreshStatus() {
  const st = await api("/api/status");
  vaultExists = st.exists;
  const pill = document.getElementById("statusPill");
  const lockBtn = document.getElementById("lockBtn");
  const unlockCard = document.getElementById("unlockCard");
  const managerArea = document.getElementById("managerArea");

  if (st.unlocked) {
    pill.textContent = "已解鎖";
    lockBtn.classList.remove("hidden");
    unlockCard.classList.add("hidden");
    managerArea.classList.remove("hidden");
    await loadEntries();
    populateSelect(document.getElementById("instSearch").value);
  } else {
    pill.textContent = st.exists ? "已鎖定" : "尚未建立";
    lockBtn.classList.add("hidden");
    unlockCard.classList.remove("hidden");
    managerArea.classList.add("hidden");
    document.getElementById("unlockTitle").textContent = st.exists ? "解鎖憑證保險箱" : "建立新憑證保險箱";
    document.getElementById("unlockDesc").textContent = st.exists
      ? "請輸入主密碼以管理加密憑證。"
      : "首次使用請設定一組強主密碼，之後所有裝置同步 data/vault.db 均需以此密碼解鎖。";
    document.getElementById("unlockBtn").textContent = st.exists ? "解鎖" : "建立並解鎖";
    document.getElementById("confirmWrap").classList.toggle("hidden", st.exists);
  }
}

async function unlockVault(e) {
  e.preventDefault();
  clearMsg();
  const pw = document.getElementById("masterPw").value;
  if (!vaultExists) {
    const confirmPw = document.getElementById("masterPwConfirm").value;
    if (pw !== confirmPw) {
      showMsg("兩次輸入的主密碼不一致。", "err");
      return;
    }
  }
  try {
    await api("/api/unlock", { method: "POST", body: JSON.stringify({ password: pw }) });
    document.getElementById("masterPw").value = "";
    document.getElementById("masterPwConfirm").value = "";
    showMsg("保險箱已解鎖。", "ok");
    await refreshStatus();
  } catch (err) {
    showMsg(err.message, "err");
  }
}

async function lockVault() {
  clearMsg();
  for (const k of Object.keys(revealedMap)) delete revealedMap[k];
  await api("/api/lock", { method: "POST", body: "{}" });
  showMsg("保險箱已鎖定，記憶體金鑰已清除。", "ok");
  await refreshStatus();
}

function renderValueCell(acct, fieldKey, showSubLabel = false) {
  const obj = acct.fields[fieldKey];
  if (!obj) return '<span class="muted">—</span>';
  const revealedObj = revealedMap[acctKey(acct.institution, acct.account_label)];
  const val = revealedObj && revealedObj[fieldKey] !== undefined ? revealedObj[fieldKey] : obj.masked;
  const sub = showSubLabel ? `<span class="val-sub">${esc(obj.label)}</span>` : "";
  return `${sub}<span class="val-chip mono">${esc(val)}</span>`;
}

function renderCardOrIdCell(acct) {
  if (acct.category === "e_ticket") {
    return acct.fields.card_no ? renderValueCell(acct, "card_no", true) : '<span class="muted">—</span>';
  }
  const keys = ["card_no", "id_no"].filter(k => acct.fields[k]);
  if (!keys.length) return '<span class="muted">—</span>';
  return keys.map(k => renderValueCell(acct, k, keys.length > 1)).join('<div style="height:4px;"></div>');
}

function renderPasswordCell(acct) {
  if (acct.category === "e_ticket") {
    const verifyKeys = ["id_no", "birthday_mmdd", "id_last4", "password"].filter(k => acct.fields[k]);
    if (!verifyKeys.length) return '<span class="muted">—</span>';
    return verifyKeys.map(k => renderValueCell(acct, k, true)).join('<div style="height:4px;"></div>');
  }
  return renderValueCell(acct, "password");
}

function renderActionButtons(acct) {
  const k = acctKey(acct.institution, acct.account_label);
  const isRevealed = Boolean(revealedMap[k]);
  const iEsc = esc(acct.institution);
  const aEsc = esc(acct.account_label);
  const lblEsc = esc(`${acct.institution_label} (${acct.account_label})`);
  const revealBtn = isRevealed
    ? `<button class="sm" onclick="hideAccount('${iEsc}','${aEsc}')">隱藏</button>`
    : `<button class="sm" onclick="revealAccount('${iEsc}','${aEsc}')">檢視</button>`;
  return `${revealBtn}
    <button class="sm" onclick="editAccount('${iEsc}','${aEsc}')">更新</button>
    <button class="sm danger" onclick="deleteAccount('${iEsc}','${aEsc}','${lblEsc}')">刪除</button>`;
}

async function loadEntries() {
  const data = await api("/api/entries");
  savedAccounts = data.accounts || [];
  const container = document.getElementById("accountsContainer");
  if (!savedAccounts.length) {
    container.innerHTML = '<div class="empty">目前尚無憑證資料，請由上方表單新增。</div>';
    return;
  }

  const rowsHtml = savedAccounts.map(a => `<tr>
    <td>
      <strong>${esc(a.institution_label)}</strong>
      <div class="val-sub">${esc(a.group)}</div>
    </td>
    <td><span class="badge tag">${esc(a.account_label)}</span></td>
    <td>${renderCardOrIdCell(a)}</td>
    <td>${renderValueCell(a, "user_id")}</td>
    <td>${renderPasswordCell(a)}</td>
    <td class="muted">${esc((a.updated_at || "").replace("T", " "))}</td>
    <td style="text-align:right;white-space:nowrap;">${renderActionButtons(a)}</td>
  </tr>`).join("");

  container.innerHTML = `<div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>機構代碼與名稱</th>
          <th>標籤</th>
          <th>卡號／身分證號</th>
          <th>使用者代號</th>
          <th>密碼</th>
          <th>最後更新</th>
          <th style="text-align:right;">操作</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
  </div>`;
}

async function saveAccount(e) {
  e.preventDefault();
  clearMsg();
  const instKey = document.getElementById("instSelect").value;
  const inst = INST_MAP[instKey];
  if (!inst) {
    showMsg("請先選擇機構。", "err");
    return;
  }

  const newLabel = currentAccountLabel();
  const isEditingSameInst = editingTarget && editingTarget.institution === inst.storage_key;
  const oldLabel = isEditingSameInst ? editingTarget.account_label : newLabel;
  const shouldRename = Boolean(isEditingSameInst && newLabel !== oldLabel);
  const existing = findExistingAccount(inst.storage_key, oldLabel);

  const fieldsPayload = {};
  const missingNew = [];
  for (const f of inst.fields) {
    const el = document.getElementById(`fld_${f.key}`);
    const val = el ? el.value.trim() : "";
    const alreadySaved = existing && existing.fields && existing.fields[f.key];
    if (val) {
      fieldsPayload[f.key] = val;
    } else if (!alreadySaved) {
      missingNew.push(f.label);
    }
  }

  const hasFieldUpdates = Object.keys(fieldsPayload).length > 0;
  if (!shouldRename && !hasFieldUpdates) {
    if (missingNew.length) {
      showMsg(`請填寫必填欄位：${missingNew.join("、")}`, "err");
    } else {
      showMsg("尚未修改標籤或任何欄位值。", "warn");
    }
    return;
  }

  try {
    let targetLabel = newLabel;
    if (shouldRename) {
      await api("/api/account/rename", {
        method: "POST",
        body: JSON.stringify({
          institution: inst.storage_key,
          old_label: oldLabel,
          new_label: newLabel,
        }),
      });
      delete revealedMap[acctKey(inst.storage_key, oldLabel)];
    }

    let savedCount = 0;
    if (hasFieldUpdates) {
      const res = await api("/api/secret/batch", {
        method: "POST",
        body: JSON.stringify({
          institution: inst.storage_key,
          account_label: targetLabel,
          fields: fieldsPayload,
        }),
      });
      savedCount = (res.saved || []).length;
    }

    delete revealedMap[acctKey(inst.storage_key, targetLabel)];
    editingTarget = null;
    document.getElementById("cancelEditBtn").classList.add("hidden");
    clearFieldInputs();
    await loadEntries();
    renderDynamicFields();

    if (shouldRename && hasFieldUpdates) {
      showMsg(`已將「${oldLabel}」重新命名為「${targetLabel}」，並更新 ${savedCount} 個欄位。`, "ok");
    } else if (shouldRename) {
      showMsg(`已將 ${inst.display_label} 的標籤「${oldLabel}」重新命名為「${targetLabel}」。`, "ok");
    } else {
      const msg = missingNew.length
        ? `已加密儲存 ${inst.display_label} [${targetLabel}] 的 ${savedCount} 個欄位（尚缺：${missingNew.join("、")}）。`
        : `已加密儲存 ${inst.display_label} [${targetLabel}] 的 ${savedCount} 個欄位。`;
      showMsg(msg, missingNew.length ? "warn" : "ok");
    }
  } catch (err) {
    showMsg(err.message, "err");
  }
}

async function revealAccount(institution, accountLabel) {
  clearMsg();
  try {
    const data = await api("/api/account/reveal", {
      method: "POST",
      body: JSON.stringify({ institution, account_label: accountLabel }),
    });
    revealedMap[acctKey(institution, accountLabel)] = data.fields || {};
    await loadEntries();
  } catch (err) {
    showMsg(err.message, "err");
  }
}

async function hideAccount(institution, accountLabel) {
  delete revealedMap[acctKey(institution, accountLabel)];
  await loadEntries();
}

function editAccount(institution, accountLabel) {
  document.getElementById("instSearch").value = "";
  populateSelect("");
  if (INST_MAP[institution]) {
    editingTarget = { institution, account_label: accountLabel };
    document.getElementById("instSelect").value = institution;
    document.getElementById("accountLabel").value = accountLabel === "default" ? "" : accountLabel;
    document.getElementById("cancelEditBtn").classList.remove("hidden");
    renderDynamicFields();
    const labelInput = document.getElementById("accountLabel");
    if (labelInput) labelInput.focus();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

async function deleteAccount(institution, accountLabel, displayLabel) {
  if (!confirm(`確定要刪除「${displayLabel}」的整筆資料嗎？`)) return;
  clearMsg();
  try {
    await api("/api/account/delete", {
      method: "POST",
      body: JSON.stringify({ institution, account_label: accountLabel }),
    });
    delete revealedMap[acctKey(institution, accountLabel)];
    showMsg(`已刪除「${displayLabel}」。`, "ok");
    await loadEntries();
    renderDynamicFields();
  } catch (err) {
    showMsg(err.message, "err");
  }
}

refreshStatus();
