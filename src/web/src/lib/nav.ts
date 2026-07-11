/**
 * Fixed navigation model for the viewer.
 *
 * Unlike astro-huge-doc, where menus are derived from a markdown content
 * tree, this viewer has a known fixed layout: the app bar sections and each
 * section's page tree are declared here and grow as milestones land.
 */

export interface AppBarItem {
  label: string;
  link: string;
  active_class?: string;
  align?: string;
}

export interface MenuItem {
  label: string;
  link?: string;
  active?: boolean;
  parent?: boolean;
  nodeKey?: string;
  items?: MenuItem[];
}

export interface TocSection {
  id: string;
  label: string;
  children?: TocSection[];
}

interface Section {
  label: string;
  link: string;
  prefix: string;
  pages: Array<{ label: string; link: string }>;
}

const SECTIONS: Section[] = [
  { label: 'Overview', link: '/', prefix: '/', pages: [] },
  {
    label: 'Sources',
    link: '/sources/roots',
    prefix: '/sources',
    pages: [
      { label: 'Roots', link: '/sources/roots' },
      { label: 'Items', link: '/sources/items' },
    ],
  },
];

function normalizePath(pathname: string): string {
  const withLeading = pathname.startsWith('/') ? pathname : `/${pathname}`;
  const cleaned = withLeading.replace(/\/{2,}/g, '/');
  if (cleaned.length > 1 && cleaned.endsWith('/')) {
    return cleaned.slice(0, -1);
  }
  return cleaned || '/';
}

function sectionFor(pathname: string): Section | undefined {
  const path = normalizePath(pathname);
  return SECTIONS.find((section) =>
    section.prefix === '/' ? path === '/' : path.startsWith(section.prefix),
  );
}

export function buildAppBarMenu(pathname: string): AppBarItem[] {
  const active = sectionFor(pathname);
  return SECTIONS.map((section) => ({
    label: section.label,
    link: section.link,
    active_class: section === active ? 'active' : '',
  }));
}

/**
 * Left pages-tree items for the section owning `pathname`. Empty when the
 * section has no subpages — per plan D4 the left menu region is then omitted
 * entirely.
 */
export function sectionPagesMenu(pathname: string): MenuItem[] {
  const section = sectionFor(pathname);
  if (!section || section.pages.length < 2) {
    return [];
  }
  const path = normalizePath(pathname);
  return section.pages.map((page) => ({
    label: page.label,
    link: page.link,
    active: normalizePath(page.link) === path,
    nodeKey: page.link,
    items: [],
  }));
}

/**
 * Right outline ToC items from a page's declared sections. `visible: false`
 * (no sections) keeps the ToC region rendered but empty; per plan D4 the
 * app-bar toggle is then disabled.
 */
export function tocFromSections(sections: TocSection[]): {
  items: MenuItem[];
  visible: boolean;
} {
  function toItem(section: TocSection): MenuItem {
    const children = section.children ?? [];
    return {
      label: section.label,
      link: `#${section.id}`,
      parent: children.length > 0,
      nodeKey: `#${section.id}`,
      items: children.map(toItem),
    };
  }
  return {
    items: sections.map(toItem),
    visible: sections.length > 0,
  };
}
