// Loaded before the RockAuto scraper, whose every request goes through fetch.
//
// The scraper follows links it finds in pages, so a page could send it to a service on the host or
// the home network: every request and every redirect is checked before it is sent. It also never
// checks the HTTP status, so without this a "you are blocked" page reads as "no parts found".
const ORIGIN = "https://www.rockauto.com";
const MAX_REDIRECTS = 3;
const upstreamFetch = globalThis.fetch;

globalThis.fetch = async (input, init = {}) => {
  let url = new URL(input);
  let request = { ...init, redirect: "manual" };
  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    // The origin is the scheme, host and port together.
    if (url.origin !== ORIGIN || url.username || url.password) {
      throw new Error("Refused to leave www.rockauto.com; this does not mean no parts exist");
    }
    const response = await upstreamFetch(url.href, request);
    const location = response.headers.get("location");
    if (response.status >= 300 && response.status < 400 && location) {
      await response.body?.cancel();
      url = new URL(location, url);
      if (response.status <= 303 && request.method === "POST") {
        const { body, ...rest } = request;
        const { "Content-Type": type, ...headers } = request.headers ?? {};
        request = { ...rest, headers, method: "GET" };
      }
      continue;
    }
    if (!response.ok) {
      throw new Error(`RockAuto answered HTTP ${response.status}; this does not mean no parts exist`);
    }
    return response;
  }
  throw new Error("RockAuto redirected too many times; this does not mean no parts exist");
};
