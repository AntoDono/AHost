export interface Health { ok: boolean, status?: number, ms?: number, path?: string, detail?: string }
export interface Proc {
  id: string, unit: string, port: number | null, command: string, runtime: string
  active: string, sub: string, boot: string, restarts: number, pid: number, memory: number | null
  since: string | null, health: Health | null
}
export interface AppInfo {
  name: string, description: string, domains: string[], mounts: string[], state: string, user: string, workdir: string
  processes: Proc[], gpus: number[], sandbox: string, legacy: { unit?: string, site?: string } | null, multi: boolean
}
export interface Gpu {
  index: number, uuid: string, name: string, bus: string, minor: number | null, total_mib: number
  used_mib?: number, util?: number, temp?: number, users: { name: string, mib: number }[]
}
export interface Observed { unit: string, active: string, sub: string, memory: number | null, since: string | null }
export interface Overview {
  apps: AppInfo[], invalid: Record<string, string>, observed: Observed[], gpus: Gpu[], time: number
  ui_domain: string | null
  system: { hostname: string, load: number[], cpus: number, mem_total: number, mem_available: number,
    disk_total: number, disk_used: number, uptime_s: number }
}
export interface RouterEntry { path: string, app: string | null, strip: boolean, note: string }
export interface RouterInfo {
  name: string, domain: string, description: string, cert: string | null, index: string | null, max_body: string | null
  entries: RouterEntry[], cert_name: string, url: string, live: boolean, pending: boolean
  errors: string[], warnings: string[], config: string
}
export interface RoutersView { routers: RouterInfo[], invalid: Record<string, string>, apps: string[] }
export type RunState = 'waiting' | 'running' | 'done' | 'failed' | 'cancelled'
export interface Holder { kind: 'app' | 'job', name: string }
export interface MachineGpu { uuid: string, name: string, healthy: boolean, holder: Holder | null }
export interface Machine {
  name: string, address: string, online: boolean, eligible: boolean, ahost: boolean, cores: number, memory_mb: number
  gpus: MachineGpu[]
}
export interface Run {
  id: string, job: string, state: RunState, priority: number, machine: string | null, gpus: string[]
  submitted: string, started: string | null, finished: string | null, exit_code: number | null, output_dir: string
}
export interface JobsView { runs: Run[], specs: string[], invalid: Record<string, string>, enabled: boolean }
export interface Spread { count: number, median: number | null, p95: number | null }
export interface MetricsWindow {
  queued: number, finished: number, failed: number, browser: number, wait: Spread, run: Spread
  types: { job_type: string, queued: number, failed: number, wait: Spread, run: Spread }[]
  browser_types: { job_type: string, ok: number, failed: number }[]
  failures: { code: string, count: number }[]
  places: { machine: string, card: string, runs: number, failed: number, busy_seconds: number }[]
}
export type WindowName = '24h' | '7d' | '30d' | 'all'
export interface MetricsReport {
  waiting: number, running: number, silent: number, events: number, skipped: number
  windows: Record<WindowName, MetricsWindow>
}
export interface JobMetrics {
  state: 'off' | 'missing' | 'error' | 'reading' | 'ready', detail: string, progress: number, report: MetricsReport | null
}
