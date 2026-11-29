import React, {createContext, useCallback, useContext, useEffect, useMemo, useRef, useState} from 'react';
import {useBeforeUnload, useBlocker, useLocation, useMatches, useNavigate} from 'react-router';
import {useTranslation} from 'react-i18next';
import {decodeDialogPath, encodeDialogPath} from './dialog-routes.js';

const DialogNavigationContext = createContext(null);

// Dialogs are children of the current page, so maps, streams, filters and
// scroll positions survive navigation into and out of a detail view.
export function DialogNavigationProvider({children}) {
    const matches = useMatches();
    const location = useLocation();
    const navigate = useNavigate();
    const {t} = useTranslation('common');
    const page = matches.findLast(match => match.handle?.dialogBase);
    const base = page?.pathname.replace(/\/$/, '') || '';
    const dialogs = useMemo(() => decodeDialogPath(location.pathname.slice(base.length), base), [base, location.pathname]);
    const seeds = useRef(new Map());
    const guards = useRef(new Map());
    const bypassGuard = useRef(false);

    useBlocker(({nextLocation}) => {
        if (bypassGuard.current) {
            bypassGuard.current = false;
            return false;
        }
        // Entering a child keeps the editor alive. Warn only when navigation
        // would discard a draft, including a phone's Back gesture.
        const discardsDraft = [...guards.current].some(([path, dirty]) => dirty
            && nextLocation.pathname !== path && !nextLocation.pathname.startsWith(`${path}/`));
        return discardsDraft && !window.confirm(t('dialog_navigation.discard_changes'));
    });
    useBeforeUnload(useCallback(event => {
        if (![...guards.current.values()].some(Boolean)) return;
        event.preventDefault();
        event.returnValue = '';
    }, []));

    const guard = useCallback((path, dirty) => {
        guards.current.set(path, dirty);
        return () => { guards.current.delete(path); };
    }, []);

    const open = useCallback((type, id, props = {}, options = {}) => {
        const dialog = {type, id: String(id), ...(options.view ? {view: options.view} : {})};
        const stack = options.replace ? [...(dialogs || []).slice(0, -1), dialog] : [...(dialogs || []), dialog];
        const pathname = base + encodeDialogPath(stack, base);
        // Callbacks and cached payloads stay in memory; URLs contain stable
        // identifiers, and direct links fetch their own data after a reload.
        seeds.current.set(pathname, props);
        navigate({pathname, search: options.search ?? location.search}, {
            replace: Boolean(options.replace),
            state: {...location.state, dialogParent: location.pathname + location.search},
            preventScrollReset: true,
        });
    }, [base, dialogs, location.pathname, location.search, location.state, navigate]);

    const close = useCallback((options = {}) => {
        // Successful saves have already persisted the draft.
        bypassGuard.current = options?.force === true;
        const parent = base + encodeDialogPath((dialogs || []).slice(0, -1), base);
        // Only traverse history when this entry was opened by the application.
        // A pasted link must close inside the app instead of leaving the site.
        if (location.state?.dialogParent) navigate(-1);
        else navigate({pathname: parent || '/', search: location.search}, {replace: true, preventScrollReset: true});
    }, [base, dialogs, location.search, location.state, navigate]);

    const select = useCallback((key, value) => {
        const search = new URLSearchParams(location.search);
        if (value == null) search.delete(key);
        else search.set(key, value);
        const target = location.pathname + (search.size ? `?${search}` : '');
        if (value == null && location.state?.selectionParent === target) navigate(-1);
        else navigate(target, {replace: value == null, preventScrollReset: true,
            state: {...location.state, selectionParent: value == null ? null : location.pathname + location.search}});
    }, [location.pathname, location.search, location.state, navigate]);

    const value = useMemo(() => page ? {
        base, dialogs, open, close, select, guard, pathname: location.pathname, search: location.search,
        seed: index => seeds.current.get(base + encodeDialogPath((dialogs || []).slice(0, index + 1), base)) || {},
    } : null, [page, base, dialogs, open, close, select, guard, location.pathname, location.search]);

    return <DialogNavigationContext.Provider value={value}>{children}</DialogNavigationContext.Provider>;
}

// Standalone dialog consumers can still supply open/onClose without a router.
export const useDialogNavigation = () => useContext(DialogNavigationContext);

const selectionId = item => typeof item === 'string' ? item : item.id || item.path || item.filename || item.url;

// Small viewers inside a routed resource get their own history entry too.
// Store only the selection ID so refresh and Forward can resolve it again.
export function useDialogSelection(key, items = []) {
    const navigation = useDialogNavigation();
    const [local, setLocal] = useState(null);
    const id = new URLSearchParams(navigation?.search).get(key);
    const selected = navigation ? items?.find(item => String(selectionId(item)) === id) || null : local;
    const setSelected = value => navigation ? navigation.select(key, value == null ? null : String(selectionId(value))) : setLocal(value);
    return [selected, setSelected];
}

export function useDialogGuard(dirty) {
    const navigation = useDialogNavigation();
    const guard = navigation?.guard;
    const path = useRef(navigation?.pathname).current;
    useEffect(() => guard?.(path, dirty), [guard, path, dirty]);
}

// Adapt existing open/onClose entry points without letting their local flags
// become a second source of truth. The route host owns the visible dialog.
export function useDialogLauncher({open, type, id, props, onClose, routed}) {
    const navigation = useDialogNavigation();
    const launched = useRef(false);
    useEffect(() => {
        if (!open) launched.current = false;
        if (!navigation || routed || !open || id == null || launched.current) return;
        launched.current = true;
        navigation.open(type, id, props, {view: props?.view});
        onClose();
    }, [navigation, routed, open, type, id, props, onClose]);
    return Boolean(navigation && !routed);
}
