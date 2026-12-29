// Executed via ego-browser nodejs, with name and args supplied on stdin.
const [action, url, limit, site] = args;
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

// Runs in the Reddit page; must stay self-contained for page.evaluate.
function redditExtract([action, url, limit]) {
  const txt = node => ((node && node.innerText) || "").trim();
  const firstText = (root, selectors) => {
    for (const selector of selectors) {
      const found = root.querySelector(selector);
      if (found && txt(found)) return txt(found);
    }
    return "";
  };
  const redditUrl = raw => {
    try {
      const u = new URL(raw, location.origin);
      const host = u.hostname.toLowerCase();
      if (u.protocol !== "https:" || u.username || u.password ||
          !(host === "reddit.com" || host.endsWith(".reddit.com") || host === "redd.it")) return null;
      return u;
    } catch { return null; }
  };
  const postFrom = node => {
    const candidates = [node.getAttribute("permalink"),
      ...[...node.querySelectorAll("a[href*='/comments/']")].map(l => l.getAttribute("href"))];
    let postPath = null;
    for (const raw of candidates) {
      const u = raw && redditUrl(raw);
      const m = u && u.pathname.match(/^(\/(?:r\/[A-Za-z0-9_]{1,21}\/)?comments\/[a-z0-9]+)(?:\/|$)/i);
      if (m) { postPath = m[1] + "/"; break; }
    }
    if (!postPath) return null;
    const title = node.getAttribute("post-title") ||
      firstText(node, ["a[slot='title']", "[slot='title']", "[data-testid='post-title']", "a[href*='/comments/']"]);
    if (!title) return null;
    const authorText = firstText(node, ["[data-testid='search-author']", "a[href*='/user/']"]);
    const authorLink = authorText.split("\n")[0].trim().replace(/^u\//, "");
    const timeNode = node.querySelector("time");
    const subMatch = [...node.querySelectorAll("a[href*='/r/']")]
      .map(a => txt(a)).find(t => /^r\/[A-Za-z0-9_]{1,21}$/.test(t));
    return {
      url: "https://www.reddit.com" + postPath,
      title,
      author: node.getAttribute("author") || authorLink || null,
      published_at: node.getAttribute("created-timestamp") || (timeNode && timeNode.getAttribute("datetime")) || null,
      text: firstText(node, ["[slot='text-body']", "[data-testid='post-body']", ".md"]) || null,
      post_id: node.getAttribute("post-id") || node.getAttribute("id") || "",
      subreddit: node.getAttribute("subreddit-prefixed-name") || subMatch || null,
    };
  };

  const host = (location.hostname || "").toLowerCase();
  if (!(host === "reddit.com" || host.endsWith(".reddit.com"))) return {rows: [], gate: null};
  if (/^\/(?:login|account\/login|register)(?:\/|$)/.test(location.pathname)) {
    return {rows: [], gate: "NEED_LOGIN"};
  }

  const rows = [];
  if (action === "read") {
    const nodes = [...document.querySelectorAll("shreddit-post")];
    const wanted = (url.match(/\/comments\/([a-z0-9]+)/i) || [])[1];
    const main = nodes.map(postFrom).filter(Boolean).find(p =>
      !wanted || p.url.toLowerCase().includes("/comments/" + wanted.toLowerCase() + "/"));
    if (main) {
      const comments = [];
      for (const node of document.querySelectorAll("shreddit-comment")) {
        const body = firstText(node, ["[slot='comment']", ".md"]);
        if (!body) continue;
        const author = node.getAttribute("author") || firstText(node, ["a[href*='/user/']"]).replace(/^u\//, "") || null;
        const link = redditUrl(node.getAttribute("permalink") || "");
        comments.push({author, text: body,
          url: link ? "https://www.reddit.com" + link.pathname : null});
        if (comments.length >= limit) break;
      }
      const lines = [main.text || "", ...comments.map(c => "\n@" + (c.author || "") + ": " + c.text)];
      rows.push({
        url: main.url, title: main.title, author: main.author, published_at: main.published_at,
        text: lines.join("\n").trim() || null,
        raw: {post_id: main.post_id, subreddit: main.subreddit,
          content_scope: "loaded_comments", exhaustive: false, comments_returned: comments.length},
      });
    }
  } else {
    let nodes = document.querySelectorAll("shreddit-post");
    if (!nodes.length && action === "search") nodes = document.querySelectorAll("[data-testid='search-post-unit']");
    const seen = new Set();
    for (const node of nodes) {
      const p = postFrom(node);
      if (!p || seen.has(p.url)) continue;
      seen.add(p.url);
      rows.push({
        url: p.url, title: p.title, author: p.author, published_at: p.published_at, text: p.text,
        raw: {post_id: p.post_id, subreddit: p.subreddit,
          content_scope: action === "search" ? "search_results" : "subreddit_listing", exhaustive: false},
      });
      if (rows.length >= limit) break;
    }
  }
  if (rows.length) return {rows, gate: null};

  const body = (document.body && document.body.innerText) || "";
  const title = document.title || "";
  if (/blocked by network security|blocked due to a network policy|whoa there, pardner/i.test(body) ||
      document.querySelector(".captcha-container, iframe[src*='hcaptcha'], #challenge-form")) {
    return {rows: [], gate: "PLATFORM_BLOCKED"};
  }
  if (/too many requests/i.test(body) || /\b429\b/.test(title) || /rate limit/i.test(title)) {
    return {rows: [], gate: "RATE_LIMITED"};
  }
  if (document.querySelector("form[action*='/login'], #loginForm") ||
      /please log in to continue|log in to view this/i.test(body)) {
    return {rows: [], gate: "NEED_LOGIN"};
  }
  if (action === "read" &&
      /this post was deleted by the person|sorry,? (?:this|that) page doesn.t exist/i.test(body)) {
    return {rows: [], gate: "NOT_FOUND"};
  }
  return {rows: [], gate: null};
}

// Runs in the X page; must stay self-contained for page.evaluate.
function twitterExtract([action, url, limit]) {
  const txt = node => ((node && node.innerText) || "").trim();
  const host = (location.hostname || "").toLowerCase();
  if (!(host === "x.com" || host.endsWith(".x.com") || host === "twitter.com" || host.endsWith(".twitter.com"))) {
    return {rows: [], gate: null};
  }
  const path = location.pathname || "";
  if (/^\/i\/flow\/login(?:\/|$)|^\/login(?:\/|$)/.test(path)) return {rows: [], gate: "NEED_LOGIN"};

  const rows = [];
  if (action === "profile") {
    const nameNode = document.querySelector("[data-testid='UserName']");
    const expected = ((url.match(/x\.com\/([A-Za-z0-9_]+)/) || [])[1] || "").toLowerCase();
    const landed = (path.match(/^\/([A-Za-z0-9_]{1,15})\/?$/) || [])[1];
    if (nameNode && expected && landed && landed.toLowerCase() === expected) {
      const lines = txt(nameNode).split("\n").map(s => s.trim()).filter(Boolean);
      const atIndex = lines.findIndex(line => line.startsWith("@"));
      const handle = atIndex >= 0 && /^@[A-Za-z0-9_]{1,15}$/.test(lines[atIndex])
        ? lines[atIndex].slice(1) : landed;
      const displayName = (atIndex > 0 ? lines.slice(0, atIndex).join(" ") : lines[0]) || handle;
      const websiteNode = document.querySelector("a[data-testid='UserUrl']");
      const joinNode = document.querySelector("[data-testid='UserJoinDate']");
      const joinTime = joinNode ? joinNode.querySelector("time") : null;
      let followers = "";
      for (const s of ["a[href$='/followers']", "a[href$='/verified_followers']"]) {
        const found = document.querySelector(s);
        if (found && txt(found)) { followers = txt(found); break; }
      }
      const followingNode = document.querySelector("a[href$='/following']");
      rows.push({
        url: "https://x.com/" + handle,
        title: displayName,
        author: handle,
        published_at: joinTime ? joinTime.getAttribute("datetime") : null,
        text: txt(document.querySelector("[data-testid='UserDescription']")) || null,
        raw: {
          screen_name: handle,
          display_name: displayName,
          location: txt(document.querySelector("[data-testid='UserLocation']")) || null,
          website: websiteNode ? websiteNode.getAttribute("href") || websiteNode.href || null : null,
          followers_text: followers || null,
          following_text: followingNode ? txt(followingNode) || null : null,
          content_scope: "profile_page",
          exhaustive: false,
        },
      });
    }
  } else {
    const focalId = (url.match(/\/status\/(\d+)/) || [])[1];
    const found = [];
    const seen = new Set();
    for (const article of document.querySelectorAll("article[data-testid='tweet']")) {
      let chosen = null, chosenId = "", chosenUser = "";
      const fallback = [];
      for (const link of article.querySelectorAll("a[href*='/status/']")) {
        try {
          const u = new URL(link.getAttribute("href") || link.href, location.origin);
          const h = u.hostname.toLowerCase();
          if (!(h === "x.com" || h.endsWith(".x.com") || h === "twitter.com" || h.endsWith(".twitter.com"))) continue;
          const m = u.pathname.match(/^\/([A-Za-z0-9_]{1,15})\/status\/(\d+)\/?$/);
          if (!m) continue;
          fallback.push([link, m[1], m[2]]);
          if (link.querySelector("time")) { chosen = link; chosenUser = m[1]; chosenId = m[2]; break; }
        } catch { /* ignore malformed link */ }
      }
      if (!chosen && fallback.length) [, chosenUser, chosenId] = fallback[0];
      if (!chosenId || seen.has(chosenId)) continue;
      seen.add(chosenId);
      const userNameNode = article.querySelector("[data-testid='User-Name']");
      const uLines = txt(userNameNode).split("\n").map(s => s.trim()).filter(Boolean);
      const atIndex = uLines.findIndex(line => line.startsWith("@"));
      const displayName = (atIndex > 0 ? uLines.slice(0, atIndex).join(" ") : uLines[0]) || null;
      const timeNode = article.querySelector("time");
      found.push({
        id: chosenId,
        item: {
          url: "https://x.com/" + chosenUser + "/status/" + chosenId,
          title: null,
          author: chosenUser,
          published_at: timeNode ? timeNode.getAttribute("datetime") : null,
          text: txt(article.querySelector("[data-testid='tweetText']")) || null,
          raw: {tweet_id: chosenId, display_name: displayName, content_scope: "", exhaustive: false},
        },
      });
    }
    if (action === "thread") {
      const focal = found.find(t => t.id === focalId);
      if (focal) {
        for (const entry of [focal, ...found.filter(t => t.id !== focalId)].slice(0, limit)) {
          entry.item.raw.is_reply = entry.id !== focalId;
          entry.item.raw.content_scope = "loaded_replies";
          rows.push(entry.item);
        }
      }
    } else {
      for (const entry of found.slice(0, limit)) {
        entry.item.raw.content_scope = action === "search" ? "search_results" : "profile_timeline";
        rows.push(entry.item);
      }
    }
  }
  if (rows.length) return {rows, gate: null};

  if (path === "/account/suspended") return {rows: [], gate: "NOT_FOUND"};
  if (path.includes("/account/access") || path.includes("login_challenge") ||
      document.querySelector("iframe[src*='arkose'], iframe[src*='funcaptcha']")) {
    return {rows: [], gate: "PLATFORM_BLOCKED"};
  }
  const mainNode = document.querySelector("[data-testid='primaryColumn']") || document.querySelector("main");
  const mainText = txt(mainNode) || txt(document.body);
  if (action !== "search" &&
      /this account doesn.t exist|sorry, that page doesn.t exist|this post doesn.t exist|hmm\.{3}this page doesn.t exist|account suspended/i.test(mainText)) {
    return {rows: [], gate: "NOT_FOUND"};
  }
  if (/rate limit|too many requests/i.test(mainText)) return {rows: [], gate: "RATE_LIMITED"};
  const loginButton = document.querySelector("[data-testid='loginButton']");
  if ((loginButton && (action === "search" || /log in|sign in/i.test(mainText))) ||
      /log in to x to|sign in to x to|join x today/i.test(mainText)) {
    return {rows: [], gate: "NEED_LOGIN"};
  }
  return {rows: [], gate: null};
}

async function gotoDomContent(page, url) {
  try {
    await page.goto(url, {timeout: 15000, waitUntil: "domcontentloaded"});
  } catch (err) {
    if (!/timed out|timeout/i.test(String(err && err.message))) throw err;
  }
}

async function redditRun(action, url, limit) {
  await page.cdp("Network.enable");
  await gotoDomContent(page, url);
  try {
    await page.waitForFunction(([action, limit]) => {
      if (action === "read") {
        if (document.querySelector("shreddit-post")) return true;
      } else {
        const count = document.querySelectorAll("shreddit-post").length ||
          document.querySelectorAll("[data-testid='search-post-unit']").length;
        if (count >= Math.min(limit, 5)) return true;
      }
      if (/^\/(?:login|account\/login)(?:\/|$)/.test(location.pathname)) return true;
      return /blocked by network security|whoa there, pardner|this post was deleted/i
        .test((document.body && document.body.innerText) || "");
    }, [action, limit], {timeout: 10000});
  } catch { /* Inspect the page for a gate even if content never appeared. */ }
  for (const {method, params} of await page.events()) {
    if (method !== "Network.responseReceived" || params.type !== "Document") continue;
    let h = "";
    try { h = new URL(params.response.url).hostname; } catch { continue; }
    if (h === "reddit.com" || h.endsWith(".reddit.com")) check(params.response.status);
  }
  const out = await page.evaluate(redditExtract, [action, url, limit]);
  if (out.gate) throw Error(out.gate);
  return out.rows;
}

async function twitterRun(action, url, limit) {
  await page.cdp("Network.enable");
  await gotoDomContent(page, url);
  try {
    await page.waitForFunction(([action, limit]) => {
      if (/^\/(?:i\/flow\/login|login)(?:\/|$)/.test(location.pathname)) return true;
      if (action === "profile") {
        if (document.querySelector("[data-testid='UserName']")) return true;
      } else if (document.querySelectorAll("article[data-testid='tweet']").length >= Math.min(limit, 3)) {
        return true;
      }
      const mainNode = document.querySelector("[data-testid='primaryColumn']") || document.querySelector("main");
      const mainText = (mainNode && mainNode.innerText) || "";
      return /doesn.t exist|account suspended|no results for|something went wrong|rate limit/i.test(mainText);
    }, [action, limit], {timeout: 20000});
  } catch { /* Inspect the page for a gate even if content never appeared. */ }
  for (const {method, params} of await page.events()) {
    if (method !== "Network.responseReceived" || params.type !== "Document") continue;
    let h = "";
    try { h = new URL(params.response.url).hostname; } catch { continue; }
    if (h === "x.com" || h.endsWith(".x.com") || h === "twitter.com" || h.endsWith(".twitter.com")) {
      check(params.response.status);
    }
  }
  const out = await page.evaluate(twitterExtract, [action, url, limit]);
  if (out.gate) throw Error(out.gate);
  if (out.rows.length) return out.rows;
  const ops = {search: ["SearchTimeline"], thread: ["TweetDetail"],
    tweets: ["UserOriginalsTimeline", "UserTweets"], profile: ["UserByScreenName"]}[action] || [];
  const events = await page.events();
  for (const {method, params} of events) {
    if (method !== "Network.responseReceived") continue;
    let pathname = "";
    try { pathname = new URL(params.response.url).pathname; } catch { continue; }
    if (!pathname.includes("/graphql/") || !ops.some(op => pathname.endsWith("/" + op))) continue;
    check(params.response.status);
    if (params.response.status !== 200 && params.response.status !== 400) continue;
    const data = await page.cdp("Network.getResponseBody", {requestId: params.requestId}).catch(() => null);
    if (!data) continue;
    let body = null;
    try { body = JSON.parse(data.base64Encoded ? Buffer.from(data.body, "base64").toString() : data.body); } catch { continue; }
    for (const err of (body && body.errors) || []) {
      const msg = String((err && err.message) || "");
      if ((err && err.code) === 88 || /rate limit/i.test(msg)) throw Error("RATE_LIMITED");
      if ((err && err.code) === 32 || /could not authenticate/i.test(msg)) throw Error("NEED_LOGIN");
      if (action === "profile" && /user has been suspended/i.test(msg)) throw Error("NOT_FOUND");
    }
  }
  return out.rows;
}

function wechatExtract(url) {
  if (location.hostname !== "mp.weixin.qq.com" || !/^https?:$/.test(location.protocol))
    return {rows: []};
  if (location.pathname === "/mp/wappoc_appmsgcaptcha")
    return {gate: "PLATFORM_BLOCKED"};
  if (!(location.search && /^\/s\/?$/.test(location.pathname)) &&
      !/^\/s\/[\w-]+\/?$/.test(location.pathname)) return {rows: []};
  const body = document.querySelector("#js_content");
  const title = document.querySelector("#activity-name, .rich_media_title")?.innerText.trim();
  const text = body?.innerText.trim();
  if (/完成验证后即可继续访问/.test(document.body.innerText) ||
      (/环境异常/.test(document.body.innerText) && (!title || !text || text === "环境异常")))
    return {gate: "PLATFORM_BLOCKED"};
  if (!title || !text) return {rows: []};
  const images = [...body.querySelectorAll("img")].map(img =>
    [img.dataset.src, img.currentSrc, img.src].find(src => /^https?:\/\//i.test(src)) || null);
  return {rows: [{url, title, text, raw: {images, image_count: images.length,
    missing_image_urls: images.filter(src => !src).length, content_scope: "js_content"}}]};
}

async function run() {
  if (site === "wechat") {
    await gotoDomContent(page, url);
    try {
      await page.waitForFunction(() => document.querySelector("#js_content")?.innerText.trim() ||
        location.pathname === "/mp/wappoc_appmsgcaptcha" ||
        /完成验证后即可继续访问|环境异常/.test(document.body.innerText), null, {timeout: 5000});
    } catch { /* Check the final DOM for a verification gate. */ }
    const out = await page.evaluate(wechatExtract, url);
    if (out.gate) throw Error(out.gate);
    return out.rows;
  }
  if (site === "reddit") return redditRun(action, url, limit);
  if (site === "twitter") return twitterRun(action, url, limit);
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
    ["NEED_LOGIN", "PLATFORM_BLOCKED", "RATE_LIMITED", "NOT_FOUND"].includes(err.message) ? err.message : "UNKNOWN"}));
}
