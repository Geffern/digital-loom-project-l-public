"use strict";

const byId = (id) => document.getElementById(id);
const chatInput = byId("chat-input");
const chatContent = byId("chat-content");
const history = byId("history");
const suggestionList = byId("suggestions");
const passwordInput = byId("password");
const accessCode = byId("access-code");
const errorNotice = byId("error");

const guestSuggestions = [
  "How do I renew a Massachusetts driver’s license?",
  "How do I apply for unemployment in Massachusetts?",
  "How can I apply for MassHealth?",
];

const residentSuggestions = [
  "What is my license status and am I eligible to renew?",
  "Prepare my renewal for mail delivery.",
  "Complete my license renewal.",
];

const welcome = {
  role: "assistant",
  text: "Hi! I can help with Massachusetts services. What would you like to do today?",
};

const dateFormatter = new Intl.DateTimeFormat("en-US", {
  dateStyle: "long",
  timeZone: "UTC",
});
const feeFormatter = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});
const signOutMarker = "project-l-sign-out-pending";

let snapshot = null;
let busy = "";
let connectionMode = "";
let shownMessages = [];
let shownSuggestions = null;

class ApiError extends Error {
  constructor(message, remaining) {
    super(message);
    this.remaining = remaining;
  }
}

async function request(path, payload) {
  const options = {
    cache: "no-store",
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  };
  if (payload !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(payload);
  }

  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError("The demo is unreachable. Check your connection and try again.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const message = typeof data?.error === "string"
      ? data.error
      : "The demo could not complete that request. Try again.";
    throw new ApiError(message, data?.remaining);
  }
  if (
    !Array.isArray(data?.messages) ||
    typeof data.signed_in !== "boolean" ||
    typeof data.access_required !== "boolean" ||
    !Number.isInteger(data.remaining) ||
    !Number.isInteger(data.limit)
  ) {
    throw new ApiError("The demo returned an unexpected response. Try again.");
  }
  return data;
}

function showError(message = "") {
  errorNotice.textContent = message;
  errorNotice.hidden = !message;
  if (message) errorNotice.focus();
}

function waitingForSignOut() {
  try {
    return sessionStorage.getItem(signOutMarker) === "1";
  } catch {
    return false;
  }
}

function rememberSignOut(pending) {
  try {
    if (pending) sessionStorage.setItem(signOutMarker, "1");
    else sessionStorage.removeItem(signOutMarker);
  } catch {
    // The current page still hides the signed-in state if session storage is unavailable.
  }
}

function appendAssistantText(container, text) {
  // Render the formatting the assistant uses without interpreting model output as HTML.
  const markup = /^#{1,6} +([^\n]+)|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|^( *)[*-] +/gm;
  let offset = 0;
  for (const match of text.matchAll(markup)) {
    const [raw, heading, bold, label, href, indent] = match;
    container.append(text.slice(offset, match.index));
    offset = match.index + raw.length;
    if (heading || bold) {
      const emphasis = document.createElement("strong");
      emphasis.textContent = heading || bold;
      container.append(emphasis);
    } else if (label) {
      const url = URL.canParse(href) ? new URL(href) : null;
      if (url?.protocol === "https:" && !url.username && !url.password
          && /(^|\.)(mass\.gov|state\.ma\.us)$/i.test(url.hostname)) {
        const link = document.createElement("a");
        link.href = url.href;
        link.textContent = label;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        container.append(link);
      } else {
        container.append(label);
      }
    } else {
      container.append(indent + "• ");
    }
  }
  container.append(text.slice(offset));
}

function appendMessage(message) {
  const row = document.createElement("div");
  const label = document.createElement("p");
  const content = document.createElement("p");
  const fromUser = message.role === "user";
  row.className = fromUser ? "message user" : "message assistant";
  label.className = "message-label";
  label.textContent = fromUser ? "You" : "Project L";
  content.className = "message-text";
  if (fromUser) content.textContent = message.text;
  else appendAssistantText(content, message.text);
  row.append(label, content);
  history.append(row);
}

function renderHistory(messages) {
  if (!messages.length) messages = [welcome];
  const appends = shownMessages.every((message, index) =>
    message.role === messages[index]?.role && message.text === messages[index]?.text
  );
  if (!appends) {
    history.replaceChildren();
    shownMessages = [];
  }
  messages.slice(shownMessages.length).forEach(appendMessage);
  shownMessages = messages;
}

function renderSuggestions(signedIn) {
  if (shownSuggestions === signedIn) return;
  const prompts = signedIn ? residentSuggestions : guestSuggestions;
  const buttons = prompts.map((prompt) => {
    const button = document.createElement("button");
    const arrow = document.createElement("span");
    button.className = "suggestion";
    button.type = "button";
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "→";
    button.append(prompt, arrow);
    button.addEventListener("click", () => {
      if (chatInput.disabled) return;
      chatInput.value = prompt;
      chatInput.focus();
    });
    return button;
  });
  suggestionList.replaceChildren(...buttons);
  shownSuggestions = signedIn;
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : dateFormatter.format(date);
}

function humanize(value) {
  if (!value) return "—";
  const label = value.toLowerCase().replaceAll("_", " ");
  return label[0].toUpperCase() + label.slice(1);
}

function renderDetails(target, rows) {
  const entries = rows.map(([label, value]) => {
    const entry = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value || "—";
    entry.append(term, detail);
    return entry;
  });
  target.replaceChildren(...entries);
}

function renderReview(review) {
  byId("review-card").hidden = !review;
  renderDetails(byId("review-details"), review ? [
    ["Draft ID", review.draft_id],
    ["License ID", review.license_id],
    ["Simulated fee", feeFormatter.format(review.fee_cents / 100)],
    ["Delivery method", humanize(review.delivery_method)],
    ["New expiration date", formatDate(review.new_expires_on)],
  ] : []);
}

function renderReceipt(receipt) {
  byId("receipt-card").hidden = !receipt;
  renderDetails(byId("receipt-details"), receipt ? [
    ["Receipt ID", receipt.receipt_id],
    ["New expiration date", formatDate(receipt.new_expires_on)],
    ["Payment status", humanize(receipt.payment_status)],
    ["Delivery method", humanize(receipt.delivery_method)],
  ] : []);
}

function renderControls() {
  const controls = [
    byId("demo-sign-in"), byId("sign-in"), byId("sign-out"), byId("access-submit"),
    byId("approve"), byId("reject"), byId("connection-retry"),
    byId("email"), passwordInput, accessCode,
  ];
  controls.forEach((control) => { control.disabled = Boolean(busy); });

  const allowChat = snapshot && !snapshot.access_required && !snapshot.review && snapshot.remaining > 0;
  chatInput.disabled = Boolean(busy) || !allowChat;
  byId("send").disabled = chatInput.disabled;
  for (const suggestion of suggestionList.children) {
    suggestion.disabled = chatInput.disabled;
  }

  let status = busy;
  if (!status && snapshot?.review) {
    status = "Approve or reject the renewal to continue.";
  }
  if (!status && snapshot?.remaining <= 0) {
    status = "You’ve reached today’s message limit.";
  }
  const chatStatus = byId("chat-status");
  chatStatus.textContent = status;
  chatStatus.hidden = !status;

  byId("startup").hidden = !busy || Boolean(snapshot && !snapshot.access_required);
  byId("startup").textContent = busy;
  byId("connection").hidden = !connectionMode || Boolean(busy);
}

function render() {
  const canShowWorkspace = snapshot && !snapshot.access_required;
  byId("workspace").hidden = !canShowWorkspace;
  byId("access-card").hidden = !snapshot?.access_required;
  byId("connection-text").textContent = connectionMode === "sign-out"
    ? "Your conversation is hidden. Retry signing out to close your demo session."
    : "The demo session is unavailable.";
  byId("connection-retry").textContent = connectionMode === "sign-out" ? "Retry sign-out" : "Retry";

  if (canShowWorkspace) {
    const { signed_in: signedIn, remaining, limit } = snapshot;
    byId("message-budget").textContent = String(Math.max(0, remaining))
      + " of " + String(limit) + " messages left today";
    byId("account-status").classList.toggle("signed-in", signedIn);
    byId("account-status-label").textContent = signedIn ? "Signed in" : "Guest";
    byId("guest-card").hidden = signedIn;
    byId("signed-in-card").hidden = !signedIn;
    renderHistory(snapshot.messages);
    renderSuggestions(signedIn);
  } else {
    history.replaceChildren();
    shownMessages = [];
  }
  renderReview(canShowWorkspace && snapshot.review);
  renderReceipt(canShowWorkspace && snapshot.receipt);
  renderControls();
}

async function perform(path, payload, activity, failureMode = "") {
  if (busy) return false;
  const priorReview = snapshot?.review?.id;
  const priorReceipt = snapshot?.receipt?.receipt_id;
  busy = activity;
  showError();
  renderControls();

  let success = false;
  let message = "";
  try {
    snapshot = await request(path, payload);
    connectionMode = "";
    success = true;
  } catch (error) {
    connectionMode = failureMode;
    if (snapshot && Number.isInteger(error.remaining)) {
      snapshot.remaining = error.remaining;
    }
    message = error.message;
  } finally {
    busy = "";
    render();
  }
  if (!success) {
    showError(message);
    return false;
  }

  chatContent.scrollTop = chatContent.scrollHeight;
  if (path !== "/api/session") {
    if (snapshot.review && snapshot.review.id !== priorReview) {
      byId("review-title").focus();
    } else if (snapshot.receipt && snapshot.receipt.receipt_id !== priorReceipt) {
      byId("receipt-title").focus();
    }
  }
  return true;
}

async function signOut() {
  if (busy) return;
  rememberSignOut(true);
  snapshot = null;
  chatInput.value = "";
  passwordInput.value = "";
  byId("email").value = "";
  byId("manual-sign-in").open = false;
  connectionMode = "sign-out";
  render();
  if (await perform("/api/sign-out", {}, "Signing out…", "sign-out")) {
    rememberSignOut(false);
    if (snapshot.access_required) accessCode.focus();
    else chatInput.focus();
  }
}

async function loadSession() {
  if (waitingForSignOut()) {
    await signOut();
    return;
  }
  await perform("/api/session", undefined, "Connecting to the demo…", "load");
}

byId("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = chatInput.value.trim();
  if (!message || chatInput.disabled) return;
  if (await perform("/api/chat", { message }, "Project L is working on your message…")) {
    chatInput.value = "";
    if (!chatInput.disabled) chatInput.focus();
  }
});

chatInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    byId("chat-form").requestSubmit();
  }
});

byId("demo-sign-in").addEventListener("click", async () => {
  if (await perform("/api/demo-sign-in", {}, "Starting your demo session…")) {
    passwordInput.value = "";
    chatInput.focus();
  }
});

byId("sign-in-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const credentials = { email: byId("email").value.trim(), password: passwordInput.value };
  passwordInput.value = "";
  if (await perform("/api/sign-in", credentials, "Signing in to the demo…")) {
    byId("manual-sign-in").open = false;
    chatInput.focus();
  }
});

byId("sign-out").addEventListener("click", signOut);

for (const decision of ["approve", "reject"]) {
  byId(decision).addEventListener("click", async () => {
    if (!snapshot?.review) return;
    const activity = decision === "approve" ? "Approving the renewal…" : "Rejecting the renewal…";
    if (await perform("/api/decision", { decision, review_id: snapshot.review.id }, activity)) {
      if (!snapshot.receipt && !chatInput.disabled) chatInput.focus();
    }
  });
}

byId("access-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const code = accessCode.value.trim();
  if (!code) return;
  accessCode.value = "";
  if (await perform("/api/access", { code }, "Checking your invite code…")) {
    chatInput.focus();
  }
});

byId("connection-retry").addEventListener("click", () =>
  connectionMode === "sign-out" ? signOut() : loadSession()
);

loadSession();
