// One color per manager, used by every chart on the site, so a team looks the
// same on the Dynasty, Chopped, playoffs and archive pages. Sean is always
// rust. Dynasty managers got the most distinct colors (they share charts with
// only nine others); Chopped-only and archive-only managers fill in the rest.
// Anyone not listed (a new manager next season) gets a stable color from the
// fallback palette by name.

export const SEAN = 'SeanRabenaldt';
export const SEAN_COLOR = '#9b3f28';

const TEAM_COLORS: Record<string, string> = {
  SeanRabenaldt: SEAN_COLOR,
  // Dynasty
  Stowers13: '#183f32',
  Sangha: '#c49a42',
  emiliosolay: '#2b5d8a',
  'B-Ray': '#7d4f9e',
  dbyrd55: '#3f8f6f',
  NLadocsi: '#6b4d32',
  agrusa17: '#b0577f',
  McInally: '#58707f',
  BTThomp: '#8c8a2e',
  // Chopped and archive
  vmaxlau: '#d07a2a',
  thefatstig: '#3d7fa8',
  gcarnes: '#5e8f2f',
  HughesLineupIsItAnyway: '#8a3f5a',
  schweb: '#46566b',
  ProfOaks: '#a68a5b',
  SamirNazir: '#2f6f6f',
  ItalianLasagna: '#c25e45',
  Jiggs24: '#5a4a8a',
  EliWorkman: '#7a7a52',
  alessandroromaa: '#4c9a9a',
  Welcome2TheIR: '#9e7a9e',
  inTreywetrust: '#2e2e2e',
  Taubitz: '#b38f2a',
};

const FALLBACK = [
  '#183f32', '#c49a42', '#2b5d8a', '#7d4f9e', '#3f8f6f', '#6b4d32',
  '#b0577f', '#58707f', '#8c8a2e', '#d07a2a', '#3d7fa8', '#5e8f2f',
];

export function teamColor(name: string | null | undefined): string {
  if (!name) return '#998f78';
  if (TEAM_COLORS[name]) return TEAM_COLORS[name];
  let hash = 0;
  for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return FALLBACK[hash % FALLBACK.length];
}

/** name -> color for a list of managers, for passing to client-side chart code. */
export function teamColorMap(names: Iterable<string>): Record<string, string> {
  const map: Record<string, string> = {};
  for (const name of names) map[name] = teamColor(name);
  return map;
}

/** Chart.js styling for one manager's line: Sean thicker and on top. */
export function teamLineStyle(name: string) {
  const color = teamColor(name);
  const isSean = name === SEAN;
  return {
    borderColor: color,
    backgroundColor: color,
    borderWidth: isSean ? 3.5 : 1.8,
    pointRadius: isSean ? 3 : 0,
    pointHoverRadius: 4,
    order: isSean ? 0 : 1,
  };
}
