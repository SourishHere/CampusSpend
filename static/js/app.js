const $ = (selector) => document.querySelector(selector);
const money = (value) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 }).format(Number(value || 0));
const today = new Date();
const currentMonth = today.toISOString().slice(0, 7);
let editingId = null;
let dailyChart = null;
let categoryChart = null;
let allExpenses = [];

const palette = ["#7668e8", "#f0a66e", "#63b998", "#6aa6dc", "#d986a1", "#e0bd63", "#65b8b8", "#9ba6b8"];
const categoryClass = (category) => String(category).toLowerCase().replace(/[^a-z]/g, "");

function showToast(message) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.add("show");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => toast.classList.remove("show"), 2600);
}
async function api(url, options = {}) {
  const response = await fetch(url, { headers: { "Content-Type": "application/json" }, ...options });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}
function selectedMonth() { return $("#monthPicker").value || currentMonth; }
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
}
function setToday() {
  $("#todayLabel").textContent = new Intl.DateTimeFormat("en-IN", { weekday: "short", day: "numeric", month: "short" }).format(today);
  $("#monthPicker").value = currentMonth;
}
async function refresh() {
  const month = selectedMonth();
  const [summary, expenses] = await Promise.all([
    api(`/api/summary?month=${encodeURIComponent(month)}`),
    api(`/api/expenses?month=${encodeURIComponent(month)}`)
  ]);
  allExpenses = expenses;
  $("#totalSpent").textContent = money(summary.total);
  $("#transactionCount").textContent = summary.count;
  $("#averageSpend").textContent = money(summary.average);
  $("#monthCaption").textContent = new Date(month + "-02T00:00:00").toLocaleDateString("en-IN", { month: "long", year: "numeric" });
  $("#topCategory").textContent = summary.categories[0]?.category || "—";
  $("#topCategoryAmount").textContent = summary.categories[0] ? money(summary.categories[0].total) + " spent" : "No expenses yet";
  $("#categoryTotal").textContent = money(summary.total);
  renderDailyChart(summary.daily);
  renderCategoryChart(summary.categories);
  renderLegend(summary.categories);
  renderExpenses(expenses);
}
function renderDailyChart(items) {
  const empty = $("#dailyEmpty");
  empty.style.display = items.length ? "none" : "flex";
  if (dailyChart) dailyChart.destroy();
  dailyChart = new Chart($("#dailyChart"), {
    type: "line",
    data: { labels: items.map(x => new Date(x.day + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" })), datasets: [{ data: items.map(x => x.total), borderColor: "#7566e8", backgroundColor: "rgba(117,102,232,.10)", fill: true, tension: .38, borderWidth: 2, pointRadius: 3, pointBackgroundColor: "#7566e8" }] },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false }, tooltip: { callbacks: { label: ctx => money(ctx.raw) } } }, scales: { x: { grid: { display: false }, ticks: { color: "#9aa3b2", maxTicksLimit: 7, font: { size: 9 } }, border: { display: false } }, y: { beginAtZero: true, grid: { color: "rgba(145,155,175,.12)" }, ticks: { color: "#9aa3b2", font: { size: 9 }, callback: value => "₹" + value }, border: { display: false } } } }
  });
}
function renderCategoryChart(items) {
  if (categoryChart) categoryChart.destroy();
  categoryChart = new Chart($("#categoryChart"), {
    type: "doughnut",
    data: { labels: items.map(x => x.category), datasets: [{ data: items.map(x => x.total), backgroundColor: palette, borderWidth: 0, hoverOffset: 4 }] },
    options: { responsive: true, maintainAspectRatio: false, cutout: "76%", plugins: { legend: { display: false }, tooltip: { callbacks: { label: ctx => ctx.label + ": " + money(ctx.raw) } } } }
  });
}
function renderLegend(items) {
  $("#categoryLegend").innerHTML = items.length ? items.map((item, i) => `<div class="legend-item"><span class="legend-dot" style="background:${palette[i % palette.length]}"></span><span>${escapeHtml(item.category)}</span><strong>${money(item.total)}</strong></div>`).join("") : '<div class="empty-legend">Category breakdown will appear here.</div>';
}
function renderExpenses(items) {
  const query = $("#searchInput").value.trim().toLowerCase();
  const category = $("#categoryFilter").value;
  const filtered = items.filter(item => (!category || item.category === category) && (!query || (item.title + " " + item.note).toLowerCase().includes(query)));
  $("#resultCount").textContent = `Showing ${filtered.length} transaction${filtered.length === 1 ? "" : "s"}`;
  $("#expenseRows").innerHTML = filtered.length ? filtered.slice(0, 50).map(item => `
    <tr><td>${escapeHtml(item.title)}${item.note ? `<div style="font-size:9px;color:#a0a8b6;font-weight:400;margin-top:3px">${escapeHtml(item.note)}</div>` : ""}</td>
    <td><span class="category-tag ${categoryClass(item.category)}">${escapeHtml(item.category)}</span></td>
    <td>${new Date(item.spent_on + "T00:00:00").toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" })}</td>
    <td>${escapeHtml(item.payment_method)}</td><td class="amount">${money(item.amount)}</td>
    <td><div class="row-actions"><button data-edit="${item.id}" aria-label="Edit ${escapeHtml(item.title)}" title="Edit">✎</button><button data-delete="${item.id}" aria-label="Delete ${escapeHtml(item.title)}" title="Delete">×</button></div></td></tr>`).join("") : '<tr><td colspan="6" class="table-empty">No matching expenses. Try another filter or add an expense.</td></tr>';
}
function openModal(item = null) {
  editingId = item?.id ?? null;
  const form = $("#expenseForm");
  form.reset();
  form.elements.spent_on.value = item?.spent_on || today.toISOString().slice(0, 10);
  if (item) {
    form.elements.title.value = item.title;
    form.elements.amount.value = item.amount;
    form.elements.category.value = item.category;
    form.elements.payment_method.value = item.payment_method;
    form.elements.note.value = item.note || "";
  }
  $("#modalTitle").textContent = item ? "Edit expense" : "Add an expense";
  $("#saveExpense").innerHTML = item ? "Update expense <span>→</span>" : "Save expense <span>→</span>";
  $("#formError").textContent = "";
  $("#expenseModal").classList.add("open");
  $("#expenseModal").setAttribute("aria-hidden", "false");
  setTimeout(() => form.elements.title.focus(), 50);
}
function closeModal() {
  $("#expenseModal").classList.remove("open");
  $("#expenseModal").setAttribute("aria-hidden", "true");
  editingId = null;
}
$("#addExpenseTop").addEventListener("click", () => openModal());
$("#closeModal").addEventListener("click", closeModal);
$("#cancelModal").addEventListener("click", closeModal);
$("#expenseModal").addEventListener("click", event => { if (event.target === $("#expenseModal")) closeModal(); });
document.addEventListener("keydown", event => { if (event.key === "Escape") closeModal(); });
$("#expenseForm").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  data.amount = Number(data.amount);
  try {
    await api(editingId ? `/api/expenses/${editingId}` : "/api/expenses", { method: editingId ? "PUT" : "POST", body: JSON.stringify(data) });
    closeModal();
    await refresh();
    showToast(editingId ? "Expense updated." : "Expense added.");
  } catch (error) { $("#formError").textContent = error.message; }
});
$("#expenseRows").addEventListener("click", async event => {
  const editButton = event.target.closest("[data-edit]");
  const deleteButton = event.target.closest("[data-delete]");
  if (editButton) {
    const item = allExpenses.find(x => x.id === Number(editButton.dataset.edit));
    if (item) openModal(item);
  }
  if (deleteButton) {
    const id = Number(deleteButton.dataset.delete);
    if (!confirm("Delete this expense? This cannot be undone.")) return;
    try { await api(`/api/expenses/${id}`, { method: "DELETE" }); await refresh(); showToast("Expense deleted."); }
    catch (error) { showToast(error.message); }
  }
});
$("#monthPicker").addEventListener("change", refresh);
$("#categoryFilter").addEventListener("change", () => renderExpenses(allExpenses));
$("#searchInput").addEventListener("input", () => renderExpenses(allExpenses));
$("#viewAllButton").addEventListener("click", () => { $("#searchInput").value = ""; $("#categoryFilter").value = ""; renderExpenses(allExpenses); $("#transactions").scrollIntoView({ behavior: "smooth" }); });
$("#loadDemo").addEventListener("click", async () => {
  try { await api("/api/demo-data", { method: "POST" }); await refresh(); showToast("Sample expenses added."); }
  catch (error) { showToast(error.message); }
});
$("#themeToggle").addEventListener("click", () => { document.body.classList.toggle("dark"); localStorage.setItem("campusspend-theme", document.body.classList.contains("dark") ? "dark" : "light"); });
if (localStorage.getItem("campusspend-theme") === "dark") document.body.classList.add("dark");
setToday();
refresh().catch(error => showToast(error.message));
