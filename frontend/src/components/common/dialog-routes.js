const TYPES = new Set(['satellites', 'observations', 'items', 'events', 'artifacts']);

const impliedType = base => base === '/files' ? 'items' : base === '/scheduler/observations' ? 'observations' : null;

export function encodeDialogPath(dialogs, base = '') {
    return dialogs.map(({type, id, view}, index) => `${index === 0 && type === impliedType(base) ? '' : `/${type}`}/${encodeURIComponent(id)}${view === 'results' ? '/results' : ''}`).join('');
}

export function decodeDialogPath(pathname, base = '') {
    const parts = pathname.split('/').filter(Boolean);
    if (parts.length && impliedType(base) && !TYPES.has(parts[0])) parts.unshift(impliedType(base));
    const dialogs = [];
    try {
        for (let index = 0; index < parts.length;) {
            const type = parts[index++];
            const id = parts[index++];
            if (!TYPES.has(type) || !id) return null;
            const dialog = {type, id: decodeURIComponent(id)};
            if (type === 'observations' && parts[index] === 'results') {
                dialog.view = parts[index++];
            }
            // Artifacts are resolved from a library folder, never from a URL
            // supplied by the browser. This also makes their links reloadable.
            if (type === 'artifacts' && dialogs.at(-1)?.type !== 'items') return null;
            dialogs.push(dialog);
        }
        return dialogs;
    } catch {
        return null;
    }
}

export function withDialogRoutes(routes) {
    return routes.map(route => ({
        ...route,
        ...(route.lazy ? {
            handle: {...route.handle, dialogBase: true},
            children: [{path: '*', element: null}],
        } : route.children ? {children: withDialogRoutes(route.children)} : {}),
    }));
}
