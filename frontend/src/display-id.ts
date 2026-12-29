/** Compact display identifier; the original ID remains the actual lookup key. */
export function displayId(id: string | null | undefined): string {
  if (!id) return '—';
  const match = /^[A-Za-z]+_([a-f0-9]{16,})$/i.exec(id);
  if (!match) return id;
  return (BigInt('0x' + match[1]) % 1000000000000n).toString().padStart(12, '0');
}
