import display from "@fontsource/protest-riot/files/protest-riot-latin-400-normal.woff2";
import displayExt from "@fontsource/protest-riot/files/protest-riot-latin-ext-400-normal.woff2";
import displayRanges from "@fontsource/protest-riot/unicode.json";
import body from "@fontsource-variable/shantell-sans/files/shantell-sans-latin-full-normal.woff2";
import bodyExt from "@fontsource-variable/shantell-sans/files/shantell-sans-latin-ext-full-normal.woff2";
import bodyRanges from "@fontsource-variable/shantell-sans/unicode.json";

// The variable package's full stylesheet also loads scripts outside the Latin subsets.
function register(family: string, weight: string, url: string, unicodeRange: string) {
  document.fonts.add(new FontFace(family, `url("${url}")`, { weight, unicodeRange, display: "swap" }));
}

register("Protest Riot", "400", displayExt, displayRanges["latin-ext"]);
register("Protest Riot", "400", display, displayRanges.latin);
register("Shantell Sans Variable", "300 800", bodyExt, bodyRanges["latin-ext"]);
register("Shantell Sans Variable", "300 800", body, bodyRanges.latin);
