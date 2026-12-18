import type { SvgIconComponent } from '@mui/icons-material';
import Article from '@mui/icons-material/Article';
import AutoAwesome from '@mui/icons-material/AutoAwesome';
import Build from '@mui/icons-material/Build';
import EventRepeat from '@mui/icons-material/EventRepeat';
import Extension from '@mui/icons-material/Extension';
import FolderOpen from '@mui/icons-material/FolderOpen';
import Insights from '@mui/icons-material/Insights';
import Psychology from '@mui/icons-material/Psychology';
import Schedule from '@mui/icons-material/Schedule';
import Workspaces from '@mui/icons-material/Workspaces';

import type { SearchSection, SearchSuggestion } from 'src/hooks/useSearch';

export type SearchKind = SearchSuggestion['kind'];

/** Each tab of the search page, with the sidebar's own icon for it. */
export const SECTIONS: Record<
  SearchSection,
  { label: string; icon: SvgIconComponent; noun: string }
> = {
  reports: { label: 'Reports', icon: Insights, noun: 'reports' },
  spaces: { label: 'Spaces', icon: Workspaces, noun: 'spaces' },
  workflows: { label: 'Workflows', icon: Schedule, noun: 'workflows' },
  toolsets: { label: 'Toolsets', icon: Extension, noun: 'toolsets or tools' },
  plugins: { label: 'Plugins', icon: Psychology, noun: 'plugins or skills' },
  scheduled_chats: {
    label: 'Scheduled chats',
    icon: EventRepeat,
    noun: 'scheduled chats',
  },
};

export const KINDS: Record<
  SearchKind,
  { label: string; icon: SvgIconComponent }
> = {
  report: { label: 'Report', icon: Article },
  space: { label: 'Space', icon: Workspaces },
  subspace: { label: 'Sub-space', icon: FolderOpen },
  workflow: { label: 'Workflow', icon: Schedule },
  toolset: { label: 'Toolset', icon: Extension },
  tool: { label: 'Tool', icon: Build },
  plugin: { label: 'Plugin', icon: Psychology },
  skill: { label: 'Skill', icon: AutoAwesome },
  scheduled_chat: { label: 'Scheduled chat', icon: EventRepeat },
};

/** Opens a detail dialog on arrival; see the pages that read it. */
export interface OpenDetailState {
  openId: string;
}

/** Where a found record lives: its page, and the dialog to open there if it has no page of its own. */
export function searchTarget(
  kind: SearchKind,
  id: string,
  parentId: string | null | undefined,
): { to: string; state?: OpenDetailState } {
  const enc = encodeURIComponent;
  switch (kind) {
    case 'report':
      return { to: `/app/reports/${enc(id)}` };
    case 'space':
      return { to: `/app/spaces/${enc(id)}` };
    case 'subspace':
      return { to: `/app/spaces/${enc(parentId ?? '')}` };
    case 'workflow':
      return { to: `/app/workflows/${enc(id)}` };
    case 'toolset':
      return { to: `/app/toolsets/${enc(id)}/tools` };
    case 'tool':
      return {
        to: `/app/toolsets/${enc(parentId ?? '')}/tools`,
        state: { openId: id },
      };
    case 'plugin':
      return { to: '/app/plugins', state: { openId: id } };
    case 'skill':
      return { to: '/app/plugins', state: { openId: parentId ?? '' } };
    case 'scheduled_chat':
      return { to: `/app/scheduled-chats/${enc(id)}` };
  }
}

export function openIdFromState(state: unknown): string | null {
  if (state && typeof state === 'object' && 'openId' in state) {
    const { openId } = state as { openId: unknown };
    if (typeof openId === 'string' && openId) return openId;
  }
  return null;
}
