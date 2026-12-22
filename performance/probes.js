import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Counter, Rate, Trend } from 'k6/metrics';

const base = __ENV.LOCAL_NATIVE === '1' ? 'http://127.0.0.1:5000' : 'http://app:5000';
const probes = { health: 'healthy', ready: 'ready' };
const users = Number(__ENV.VUS || 5);
if (!Number.isInteger(users) || users < 1 || users > 100) {
  throw new Error("VUS must be between 1 and 100");
}
const stages = { baseline: 1, concurrent: users };
const stats = {};
const thresholds = {};
for (const phase of Object.keys(stages)) {
  for (const path of Object.keys(probes)) {
    const key = phase + '_' + path;
    stats[key] = {
      count: new Counter(key + '_requests'),
      errors: new Rate(key + '_errors'),
      latency: new Trend(key + '_ms', true),
    };
    thresholds[key + '_requests'] = ['count>0'];
    thresholds[key + '_errors'] = ['rate==0'];
    if (__ENV.P95_MS) {
      const target = Number(__ENV.P95_MS);
      if (!(target > 0 && Number.isFinite(target))) throw new Error('Invalid P95_MS');
      thresholds[key + '_ms'] = ['p(95)<' + target];
    }
  }
}

export const options = {
  scenarios: {
    baseline: { executor: 'constant-vus', vus: stages.baseline, duration: '30s', gracefulStop: '9s' },
    concurrent: { executor: 'constant-vus', vus: stages.concurrent, startTime: '40s',
                  duration: '30s', gracefulStop: '9s' },
  },
  thresholds,
  summaryTrendStats: ['med', 'p(95)', 'max'],
};

function probe(path) {
  const result = http.get(base + '/' + path, {
    timeout: '4s', redirects: 0, tags: { name: 'GET /' + path },
  });
  let valid = false;
  try {
    valid = result.status === 200 && result.json('status') === probes[path];
  } catch (_) {
    valid = false;
  }
  const key = exec.scenario.name + '_' + path;
  const metric = stats[key];
  metric.count.add(1);
  metric.errors.add(!valid);
  if (valid) metric.latency.add(result.timings.duration);
  check(result, { [key + ' returned expected JSON']: () => valid });
}

export default function () {
  const first = (__VU + __ITER) % 2 === 0;
  probe(first ? 'health' : 'ready');
  probe(first ? 'ready' : 'health');
  sleep(0.5);
}

export function handleSummary(data) {
  const lines = ['RelayDesk | 30 seconds per phase | successful response times in ms',
    'Phase / endpoint       Requests   Errors      P50      P95      Max'];
  for (const key of Object.keys(stats)) {
    const count = data.metrics[key + '_requests'].values.count;
    const errors = data.metrics[key + '_errors'].values.rate;
    const trend = data.metrics[key + '_ms'];
    const value = (field) => (trend && Number.isFinite(trend.values[field])
      ? trend.values[field].toFixed(2) : 'N/A').padStart(9);
    lines.push(key.padEnd(23) + String(count).padStart(8) +
      (count ? (100 * errors).toFixed(2) + '%' : 'N/A').padStart(9) +
      value('med') + value('p(95)') + value('max'));
  }
  for (const phase of Object.keys(stages)) {
    const total = Object.keys(probes).reduce((n, path) =>
      n + data.metrics[phase + '_' + path + '_requests'].values.count, 0);
    lines.push(phase + ' (' + stages[phase] + ' VUs) ~ ' + (total / 30).toFixed(2) + ' requests/s');
  }
  const failed = Object.keys(data.metrics).filter(name =>
    Object.values(data.metrics[name].thresholds || {}).some(t => !t.ok));
  lines.push(failed.length ? 'FAIL ' + failed.join(', ') : 'PASS all configured thresholds');
  return { stdout: lines.join('\n') + '\n' };
}
