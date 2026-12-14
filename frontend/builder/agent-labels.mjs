// Use the same role names as the homepage trace. Keep package IDs for forms and permissions.
import '../viewer/trace-model.js';

export function displayAgentName(scenarioRef, name) {
  return globalThis.TraceModel.agentLabel(scenarioRef?.split('/')[0], name);
}
