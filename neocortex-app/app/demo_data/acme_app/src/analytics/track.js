import mixpanel from 'mixpanel-browser';

export function track(name, properties = {}) {
  mixpanel.track(name, properties);
}
