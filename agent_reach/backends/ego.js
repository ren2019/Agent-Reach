// Executed via ego-browser nodejs, with name and args supplied on stdin.
const [action, url, limit] = args;
const defaults = (await profiles()).filter(p => p.isDefault);
if (defaults.length !== 1) throw Error("No unique default profile");
const task = await createTaskSpace(name, {profileId: defaults[0].id});
const page = task.page("p1");

function check(code) {
  if ([401, -101].includes(code)) throw Error("NEED_LOGIN");
  if (429 === code) throw Error("RATE_LIMITED");
  if ([403, 412, -352, -412, -403].includes(code)) throw Error("PLATFORM_BLOCKED");
}

async function subtitle() {
  let player;
  for (const {method, params} of await page.events()) {
    if (method !== "Network.responseReceived") continue;
    const response = params.response;
    if (params.type === "Document") check(response.status);
    if (!response.url.startsWith("https://api.bilibili.com/x/player/wbi/v2?")) continue;
    check(response.status);
    const {body, base64Encoded} = await page.cdp("Network.getResponseBody", {requestId: params.requestId});
    player = JSON.parse(base64Encoded ? Buffer.from(body, "base64").toString() : body);
    check(player.code);
  }
  if (player?.code !== 0) return [];
  const tracks = player?.data?.subtitle?.subtitles || [];
  if (!tracks.length && player?.data?.login_mid === 0) throw Error("NEED_LOGIN");
  const track = tracks.find(t => t.lan === "ai-zh") || tracks[0];
  if (!track?.subtitle_url) return [];
  const link = new URL(track.subtitle_url, url);
  if (link.protocol !== "https:" || !link.hostname.endsWith(".hdslb.com")) return [];
  const res = await page.fetch(link.href, {timeout: 5000});
  check(res.status);
  const lines = JSON.parse(res.body).body.map(line => line.content).filter(Boolean);
  if (!lines.length) return [];
  return [{url, title: await page.title(), text: lines.join("\n"),
           raw: {language: track.lan, segments: lines.length}}];
}

function notes([action, url, limit]) {
  const text = (root, selector) => root.querySelector(selector)?.innerText.trim();
  if (action === "search") {
    return [...document.querySelectorAll("section.note-item")].flatMap(node => {
      const href = node.querySelector("a.cover")?.href;
      const title = text(node, ".title");
      return title && href && new URL(href).origin === location.origin
        ? [{url: href, title, author: text(node, ".author .name")}] : [];
    }).slice(0, limit);
  }
  if (action === "read") {
    const title = text(document, "#detail-title"), body = text(document, "#detail-desc");
    return title || body ? [{title, text: body, url}] : [];
  }
  return [...document.querySelectorAll(".parent-comment")].slice(0, limit).flatMap(parent =>
    [...parent.querySelectorAll(".comment-item")].map((node, i) => ({
      url, text: text(node, ".content"), author: text(node, ".author .name"),
      raw: {is_reply: i > 0, content_scope: "loaded_comments", exhaustive: false}
    })).filter(row => row.text));
}

async function run() {
  const video = action === "subtitle";
  await page.cdp("Network.enable");
  await page.goto(url, {timeout: 12000});
  try {
    await page.waitForFunction(action => {
      if (document.querySelector(".login-modal, .captcha-container")) return true;
      if (action === "subtitle") return performance.getEntriesByType("resource")
        .some(r => r.name.includes("/player/wbi/v2?"));
      return !!document.querySelector({search: "section.note-item .title",
        read: "#detail-title, #detail-desc", comments: ".parent-comment .content"}[action]);
    }, action, {timeout: 6000});
  } catch { /* Inspect the page for a gate even if content never appeared. */ }
  if (!video) {
    for (const {method, params} of await page.events()) {
      if (method !== "Network.responseReceived") continue;
      const resource = new URL(params.response.url);
      if (params.type === "Document") check(params.response.status);
      if (!resource.hostname.endsWith(".xiaohongshu.com") ||
          !/\/(search\/notes|comment\/page|feed)$/.test(resource.pathname)) continue;
      check(params.response.status);
      if (params.response.mimeType !== "application/json") continue;
      const data = await page.cdp("Network.getResponseBody", {requestId: params.requestId}).catch(() => null);
      if (!data || data.base64Encoded) continue;
      const result = JSON.parse(data.body);
      if (result.success !== false) continue;
      const message = result.msg || result.message || "";
      if (/频繁|频率过高/.test(message)) throw Error("RATE_LIMITED");
      if (/登录/.test(message)) throw Error("NEED_LOGIN");
      if (/验证|风控|受限|异常/.test(message)) throw Error("PLATFORM_BLOCKED");
      if (/繁忙/.test(message)) throw Error("BUSY");
    }
  }
  const gate = await page.evaluate(() => {
    const notice = document.querySelector(".error-wrapper, .reds-alert, .verify-container")?.innerText || "";
    const title = document.querySelector("h1.video-title, #detail-title, section.note-item") ? "" : document.title;
    const status = title + " " + notice;
    if (/访问频繁|请求过于频繁|访问频率过高/.test(status)) return "RATE_LIMITED";
    if (/安全验证|验证码|访问受限|异常访问/.test(status) || /\/captcha\//.test(location.pathname) || document.querySelector(".captcha-container"))
      return "PLATFORM_BLOCKED";
    if (/请先登录|登录后查看/.test(notice) || document.querySelector(".login-modal") || /\/login(\/|$)/.test(location.pathname))
      return "NEED_LOGIN";
  });
  if (gate) throw Error(gate);
  const host = new URL(await page.url()).hostname;
  if (video ? host !== "www.bilibili.com" : !host.endsWith(".xiaohongshu.com")) return [];
  return video ? subtitle() : page.evaluate(notes, args);
}

try {
  console.log("REACH:" + JSON.stringify({rows: await run()}));
} catch (err) {
  console.log("REACH:" + JSON.stringify({error: /busy|control/i.test(err.message) ? "BUSY" :
    ["NEED_LOGIN", "PLATFORM_BLOCKED", "RATE_LIMITED"].includes(err.message) ? err.message : "UNKNOWN"}));
}
