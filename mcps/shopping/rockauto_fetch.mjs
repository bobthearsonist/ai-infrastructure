// Loaded before the RockAuto scraper, which never checks the HTTP status: without this, a page
// saying the request was blocked reads as "no parts found".
const upstreamFetch = globalThis.fetch;

globalThis.fetch = async (url, init) => {
  const response = await upstreamFetch(url, init);
  if (!response.ok) {
    throw new Error(`RockAuto answered HTTP ${response.status}; this does not mean no parts exist`);
  }
  const { hostname } = new URL(response.url);
  if (hostname !== "www.rockauto.com") {
    throw new Error(`RockAuto redirected to ${hostname}; this does not mean no parts exist`);
  }
  return response;
};
