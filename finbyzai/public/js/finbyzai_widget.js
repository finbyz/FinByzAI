/* FinByzAI chat widget. One script tag:
 *   <script src="https://YOUR-SITE/assets/finbyzai/js/finbyzai_widget.js"
 *           data-agent="AGENT" data-key="PUBLIC KEY ID" async></script>
 * Theme it with CSS variables on the page (--finbyzai-accent, --finbyzai-bg, --finbyzai-text,
 * --finbyzai-radius, --finbyzai-font). The key id is public; the server checks the page's origin.
 * Nothing is put in a URL, and text is always inserted as text. */
(function () {
	"use strict";
	var script = document.currentScript;
	if (!script || window.__finbyzaiWidget) return;
	window.__finbyzaiWidget = true;
	var agent = script.dataset.agent;
	var key = script.dataset.key;
	var api = (script.dataset.api || new URL(script.src).origin).replace(/\/$/, "");
	var base = api + "/api/method/finbyzai.hub.api.v1.";
	var store = {
		get: function (k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
		set: function (k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
	};
	var visitorKey = "finbyzai:" + key + ":visitor";
	var convoKey = "finbyzai:" + key + ":" + agent + ":conversation";
	var state = { conversation: store.get(convoKey), busy: false, config: null, handedOff: false };

	function headers() {
		var h = { "X-FinByzAI-Key": key };
		var visitor = store.get(visitorKey);
		if (visitor) h["X-FinByzAI-Visitor"] = visitor;
		return h;
	}
	function call(method, name, params) {
		var url = base + name, options = { method: method, headers: headers(), credentials: "include" };
		var query = new URLSearchParams(params || {}).toString();
		if (method === "GET") { url += "?" + query; } else {
			options.body = query;
			options.headers["Content-Type"] = "application/x-www-form-urlencoded";
		}
		return fetch(url, options);
	}
	function json(response) {
		return response.json().then(function (body) {
			if (!response.ok) throw new Error("request failed");
			return body.message;
		});
	}

	var host = document.createElement("div");
	host.id = "finbyzai-widget-host";
	var root = host.attachShadow({ mode: "open" });
	root.innerHTML =
		"<style>" +
		":host{all:initial}" +
		".fz{position:fixed;right:20px;bottom:20px;z-index:2147483000;font-family:var(--finbyzai-font,system-ui,sans-serif);font-size:14px;color:var(--finbyzai-text,#1b2330)}" +
		".launcher{width:56px;height:56px;border-radius:50%;border:0;cursor:pointer;background:var(--finbyzai-accent,#0b2a4a);color:#fff;font-size:24px;box-shadow:0 4px 16px rgba(0,0,0,.25)}" +
		".panel{display:none;flex-direction:column;width:360px;max-width:calc(100vw - 24px);height:520px;max-height:calc(100vh - 100px);background:var(--finbyzai-bg,#fff);border-radius:var(--finbyzai-radius,12px);box-shadow:0 8px 32px rgba(0,0,0,.28);overflow:hidden;margin-bottom:12px}" +
		".open .panel{display:flex}" +
		".head{padding:12px 14px;background:var(--finbyzai-accent,#0b2a4a);color:#fff;display:flex;justify-content:space-between;align-items:center;font-weight:600}" +
		".head button{background:none;border:0;color:#fff;cursor:pointer;font-size:18px}" +
		".log{flex:1;overflow:auto;padding:12px;display:flex;flex-direction:column;gap:8px}" +
		".m{max-width:85%;padding:8px 10px;border-radius:10px;white-space:pre-wrap;word-wrap:break-word}" +
		".visitor{align-self:flex-end;background:var(--finbyzai-accent,#0b2a4a);color:#fff}" +
		".agent,.staff{align-self:flex-start;background:#eef1f5}.staff{border-left:3px solid #f5a623}" +
		".note{font-size:12px;color:#667085;text-align:center}" +
		".foot{border-top:1px solid #e3e7ee;padding:8px}" +
		"form{display:flex;gap:6px}input{flex:1;padding:8px;border:1px solid #c9d1dc;border-radius:8px;font:inherit}" +
		"form button,.person{border:0;border-radius:8px;padding:8px 12px;cursor:pointer;background:var(--finbyzai-accent,#0b2a4a);color:#fff;font:inherit}" +
		".person{background:none;color:var(--finbyzai-accent,#0b2a4a);padding:4px 0;font-size:12px;text-decoration:underline}" +
		".consent{font-size:11px;color:#667085;margin-top:6px}" +
		"</style>" +
		'<div class="fz"><div class="panel"><div class="head"><span class="title"></span><button class="close" aria-label="Close">×</button></div>' +
		'<div class="log" role="log" aria-live="polite"></div><div class="foot"><form><input maxlength="4000" aria-label="Message" autocomplete="off"><button>Send</button></form>' +
		'<button class="person" hidden type="button">Talk to a person</button><div class="consent"></div></div></div>' +
		'<button class="launcher" aria-label="Chat">💬</button></div>';
	var el = function (sel) { return root.querySelector(sel); };
	var fz = el(".fz"), log = el(".log"), input = el("input"), person = el(".person");

	function add(role, text) {
		var node = document.createElement("div");
		node.className = "m " + role;
		node.textContent = text;
		log.appendChild(node);
		log.scrollTop = log.scrollHeight;
		return node;
	}
	function note(text) {
		var node = document.createElement("div");
		node.className = "note";
		node.textContent = text;
		log.appendChild(node);
	}
	function render(messages) {
		log.textContent = "";
		if (state.config && state.config.greeting) add("agent", state.config.greeting);
		messages.forEach(function (m) { add(m.role, m.text); });
	}
	function open() {
		fz.classList.add("open");
		if (state.config) return;
		call("GET", "widget_config", { agent: agent }).then(json).then(function (config) {
			state.config = config;
			el(".title").textContent = config.title;
			el(".consent").textContent = config.consent;
			person.hidden = !config.handoff;
			if (!state.conversation) return render([]);
			return call("GET", "get_conversation", { conversation: state.conversation }).then(json).then(function (c) {
				state.handedOff = c.status === "Handed off";
				render(c.messages);
				if (state.handedOff) note("A person has joined this chat.");
			}).catch(function () { state.conversation = null; render([]); });
		}).catch(function () { note("Chat is not available here."); });
	}
	function ensureConversation() {
		if (state.conversation) return Promise.resolve();
		return call("POST", "start_conversation", { agent: agent }).then(json).then(function (c) {
			state.conversation = c.conversation;
			store.set(convoKey, c.conversation);
			if (c.visitor_token) store.set(visitorKey, c.visitor_token);
		});
	}
	// When the stream gives up early (STREAM_SECONDS elapsed, or the server was over its
	// concurrent-stream cap), the run keeps going server-side. Poll get_conversation instead
	// of holding a second connection open, and only ever update the one placeholder bubble
	// already in the log (never call render()/add() here), so this can never create a
	// duplicate message or start the run again.
	var POLL_INTERVAL_MS = 2500;
	var MAX_POLL_ATTEMPTS = 60; // ~2.5 minutes

	function pollUntilDone(target, attemptsLeft) {
		if (attemptsLeft === undefined) attemptsLeft = MAX_POLL_ATTEMPTS;
		return call("GET", "get_conversation", { conversation: state.conversation }).then(json).then(function (c) {
			state.handedOff = c.status === "Handed off";
			if (c.running && attemptsLeft > 0) {
				return new Promise(function (resolve) { setTimeout(resolve, POLL_INTERVAL_MS); })
					.then(function () { return pollUntilDone(target, attemptsLeft - 1); });
			}
			var last = c.messages[c.messages.length - 1];
			if (last && last.role === "agent") target.textContent = last.text;
			else if (c.running) target.textContent = "Still working on it. Check back soon.";
		}).catch(function () { /* leave the placeholder text as-is; the user can resend */ });
	}

	function readStream(response, target) {
		var reader = response.body.getReader(), decoder = new TextDecoder(), buffer = "";
		var waitForCompletion = null;
		function pump() {
			return reader.read().then(function (r) {
				if (r.done) return;
				buffer += decoder.decode(r.value, { stream: true });
				var parts = buffer.split("\n\n");
				buffer = parts.pop();
				parts.forEach(function (part) {
					var name = (part.match(/^event: (.*)$/m) || [])[1];
					var data = (part.match(/^data: (.*)$/m) || [])[1];
					if (!name || !data) return;
					var body = JSON.parse(data);
					if (name === "delta") target.textContent += body.text;
					if (name === "message") target.textContent = body.text;
					if (name === "error") target.textContent = body.message;
					if (name === "handoff") { state.handedOff = true; target.remove(); note("Sent to a person."); }
					if (name === "pending" || name === "busy") {
						target.textContent = (name === "busy") ? "…" : (target.textContent || "…");
						waitForCompletion = pollUntilDone(target);
					}
				});
				return pump();
			});
		}
		return pump().then(function () { return waitForCompletion; });
	}
	function send(text) {
		if (state.busy || !text) return;
		state.busy = true;
		add("visitor", text);
		var target = add("agent", "…");
		ensureConversation().then(function () {
			return call("POST", "send_message", { conversation: state.conversation, message: text });
		}).then(function (response) {
			if (!response.ok) throw new Error("failed");
			return readStream(response, target);
		}).catch(function () { target.textContent = "That did not go through. Try again."; })
			.then(function () { state.busy = false; });
	}

	el("form").addEventListener("submit", function (event) {
		event.preventDefault();
		var text = input.value.trim();
		input.value = "";
		send(text);
	});
	person.addEventListener("click", function () {
		ensureConversation().then(function () {
			return call("POST", "handoff", { conversation: state.conversation });
		}).then(json).then(function () { state.handedOff = true; note("A person will reply here."); })
			.catch(function () { note("A person could not be reached. Try again later."); });
	});
	el(".launcher").addEventListener("click", function () { fz.classList.contains("open") ? fz.classList.remove("open") : open(); });
	el(".close").addEventListener("click", function () { fz.classList.remove("open"); });
	// the page may open or close the chat with postMessage, from its own origin only
	window.addEventListener("message", function (event) {
		if (event.origin !== window.location.origin || !event.data) return;
		if (event.data.type === "finbyzai:open") open();
		if (event.data.type === "finbyzai:close") fz.classList.remove("open");
	});
	// while a person is in the chat, look for their replies
	setInterval(function () {
		if (!state.handedOff || !state.conversation || !fz.classList.contains("open")) return;
		call("GET", "get_conversation", { conversation: state.conversation }).then(json).then(function (c) { render(c.messages); });
	}, 5000);
	document.body.appendChild(host);
})();
