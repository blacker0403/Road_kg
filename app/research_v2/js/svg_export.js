import { $, esc } from './api.js';

export const ink = '#14201c', muted = '#4d5c57', blue = '#0072b2', green = '#007859', orange = '#bd4c00';
export const rect = (x, y, w, h, fill, r = 0) =>
  `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${fill}" rx="${r}"/>`;
export const text = (x, y, s, size = 13, color = muted, anchor = 'start', weight = 400) =>
  `<text x="${x}" y="${y}" font-size="${size}" fill="${color}" text-anchor="${anchor}" font-weight="${weight}">${esc(s)}</text>`;
export const line = (x1, y1, x2, y2, color = '#dbe4df', width = 1, dash = '') =>
  `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${color}" stroke-width="${width}" stroke-dasharray="${dash || 'none'}"/>`;
export const dot = (x, y, r, color, title = '') =>
  `<circle cx="${x}" cy="${y}" r="${r}" fill="${color}"><title>${esc(title)}</title></circle>`;
export const svg = (w, h, title, body) =>
  `<svg role="img" aria-label="${esc(title)}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-variant-numeric="tabular-nums"><title>${esc(title)}</title>${body}</svg>`;

export function bindExport(id, title, source, caption) {
  $(id).onclick = () => {
    const graph = typeof source === 'function' ? source() : $(source).querySelector('svg');
    if (!graph) return;
    const [, , w, h] = graph.getAttribute('viewBox').split(/\s+/).map(Number);
    const width = Math.max(590, w + 48);
    const note = caption();
    const rows = [''];
    const maxLength = Math.floor((width - 48) / 12);
    for (const part of note.split(' · ')) {
      const next = [rows.at(-1), part].filter(Boolean).join(' · ');
      if (rows.at(-1) && next.length > maxLength) rows.push(part);
      else rows[rows.length-1] = next;
    }
    const height = h + 84 + 20 * rows.length;
    const body = rect(0, 0, width, height, 'white') + text(24, 32, title, 18, ink, 'start', 600)
      + `<g transform="translate(24,50)">${graph.innerHTML}</g>`
      + rows.map((s, i) => text(24, h + 72 + i * 20, s, 12)).join('');
    const xml = svg(width, height, title + ' · ' + note, body).replace('<svg ', `<svg width="${width}" height="${height}" `);
    const url = URL.createObjectURL(new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n', xml], { type: 'image/svg+xml' }));
    const a = document.createElement('a');
    a.download = title + '.svg';
    a.href = url;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
}
