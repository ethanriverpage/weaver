/* The console's icons: 24-unit line drawings in the text colour. Decorative, so whatever holds one
 * needs its own label (see IconLink and IconButton). */
const PATHS = {
  cake: 'M4 21h16M5 21v-9h14v9M5 16c1.2 1.3 2.3 1.3 3.5 0s2.3-1.3 3.5 0 2.3 1.3 3.5 0 2.3-1.3 3.5 0M12 12V8M12 5.2v-.1',
  archive: 'M3 4h18v5H3zM5 9v11h14V9M10 13h4',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5',
  columns: 'M3 5h18v14H3zM9 5v14M15 5v14',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  close: 'M6 6l12 12M18 6L6 18',
  edit: 'M4 20l1-4L16.5 4.5l3 3L8 19zM14 7l3 3',
  back: 'M20 12H4M10 6l-6 6 6 6',
  forward: 'M4 12h16M14 6l6 6-6 6',
  previous: 'M15 5l-7 7 7 7',
  next: 'M9 5l7 7-7 7',
  download: 'M12 4v11M7 10.5l5 5 5-5M4 20h16',
  unarchive: 'M3 4h18v5H3zM5 9v11h14V9M12 17v-5M9.5 14.5L12 12l2.5 2.5',
  refresh: 'M20 11a8 8 0 0 0-14.5-3.5L4 9M4 4v5h5M4 13a8 8 0 0 0 14.5 3.5L20 15M20 20v-5h-5',
  pause: 'M8 5v14M16 5v14',
  play: 'M7 4.5v15l12-7.5z',
  copy: 'M9 9h11v11H9zM15 9V4H4v11h5',
  check: 'M4 12.5l5 5L20 6.5',
  calendar: 'M4 6h16v14H4zM4 10.5h16M8 3v4M16 3v4M12 13v5M9.5 15.5h5',
  help: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18M9.4 9.6a2.6 2.6 0 1 1 3.7 2.4c-.8.4-1.1.9-1.1 1.8M12 16.7v.1',
  addPerson: 'M10 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8M3 21v-1a6 6 0 0 1 6-6h2a6 6 0 0 1 4 1.5M18 15v6M15 18h6',
}
export type IconName = keyof typeof PATHS

export function Icon({ name }: { name: IconName }) {
  return <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d={PATHS[name]} /></svg>
}
