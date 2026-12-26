import { createContext, useContext } from 'react';

// Feature flags from GET /api/v1/config (features.*). Lets operators turn whole
// features on/off without a rebuild. Add a flag here and read it with
// useFeature(); the backend source of truth is reporting/settings.py.
export interface Features {
  chat: boolean;
  chat_schedules: boolean;
  chat_connections: boolean;
  chat_elicitation?: boolean;
  query_generation?: boolean;
  graph_sync?: boolean;
  // External MCP servers must be declared in a plugin's mcp.json.
  plugin_mcp_declarations?: boolean;
}

// Disabled defaults prevent feature UI from flashing before GET /api/v1/config
// resolves. App.tsx applies BACKEND_DEFAULT_FEATURES after the config response.
export const DEFAULT_FEATURES: Features = {
  chat: false,
  chat_schedules: false,
  chat_connections: false,
  query_generation: false,
  graph_sync: false,
};

export const BACKEND_DEFAULT_FEATURES: Features = {
  chat: true,
  chat_schedules: true,
  // External gateways are opt-in, so an older backend has none configured.
  chat_connections: false,
  // Newer than the flag mechanism, so a backend that omits it lacks the route.
  query_generation: false,
  graph_sync: false,
};

export const FeaturesContext = createContext<Features>(DEFAULT_FEATURES);

export function useFeature(name: keyof Features): boolean {
  return useContext(FeaturesContext)[name] === true;
}
