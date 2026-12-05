/** Sample attachments generated at runtime (no bundled binaries, no network): a canvas PNG and a tiny hand-written 2-page PDF. */
import { SAMPLE_IMAGE_NAME, SAMPLE_PDF_NAME } from '../chat/scripts';

async function acPng(): Promise<File> {
  const c = document.createElement('canvas'); c.width = 900; c.height = 600; const g = c.getContext('2d')!;
  g.fillStyle = '#161a1e'; g.fillRect(0, 0, 900, 600);
  g.fillStyle = '#0a283c'; g.strokeStyle = '#50a0c8'; g.lineWidth = 6; g.beginPath(); g.roundRect(60, 60, 780, 480, 40); g.fill(); g.stroke();
  g.fillStyle = '#78dcff'; g.font = 'bold 220px sans-serif'; g.fillText('27°', 170, 360);
  g.fillStyle = '#ffaa78'; g.font = '56px sans-serif'; g.fillText('COOL   AUTO   E5', 120, 490);
  const blob: Blob = await new Promise(r => c.toBlob(b => r(b!), 'image/png'));
  return new File([blob], SAMPLE_IMAGE_NAME, { type: 'image/png' });
}
function billPdf(): File {
  const pages = ['IEC electricity bill - September 2026', 'Total due: 412.60 ILS (August: 368.10)'];
  const objs = ['<< /Type /Catalog /Pages 2 0 R >>', `<< /Type /Pages /Kids [${pages.map((_, i) => `${3 + i * 2} 0 R`).join(' ')}] /Count ${pages.length} >>`];
  const font = 3 + pages.length * 2;
  pages.forEach(t => { const st = `BT /F1 24 Tf 72 760 Td (${t}) Tj ET`;
    objs.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 ${font} 0 R >> >> /Contents ${objs.length + 2} 0 R >>`);
    objs.push(`<< /Length ${st.length} >>\nstream\n${st}\nendstream`); });
  objs.push('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>');
  let out = '%PDF-1.4\n'; const offs: number[] = [];
  objs.forEach((o, i) => { offs.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const x = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${offs.map(o => String(o).padStart(10, '0') + ' 00000 n \n').join('')}trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${x}\n%%EOF\n`;
  return new File([out], SAMPLE_PDF_NAME, { type: 'application/pdf' });
}
export async function sampleFiles(): Promise<File[]> { return [await acPng(), billPdf()]; }
