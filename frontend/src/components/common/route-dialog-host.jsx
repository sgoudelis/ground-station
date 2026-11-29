import React, {useEffect, useState} from 'react';
import {useSelector} from 'react-redux';
import {useTranslation} from 'react-i18next';
import {useDialogNavigation} from './dialog-navigation.jsx';
import {useSocket} from './socket.jsx';
import DialogLoadState from './dialog-load-state.jsx';
import ObservationFormDialog from '../scheduler/observation-form-dialog.jsx';
// Keep detail-only maps and file viewers out of the initial application shell.
const SatelliteInfoDialog = React.lazy(() => import('../satellites/satellite-info-page.jsx')
    .then(module => ({default: module.SatelliteInfoDialog})));
const ObservationDataDialog = React.lazy(() => import('../scheduler/observation-data-dialog.jsx'));

function ResourceDialog({dialog, seed, active}) {
    const {socket} = useSocket();
    const navigation = useDialogNavigation();
    const {t} = useTranslation(['common', 'satellites']);
    const [result, setResult] = useState({data: null, error: null});
    const livePosition = useSelector(state => state.earthViewTrack?.selectedSatellitePositions?.[dialog.id]);
    const satellite = dialog.type === 'satellites';
    const isNew = !satellite && dialog.id === 'new';

    useEffect(() => {
        if (isNew) return;
        let disposed = false;
        const load = async () => {
            try {
                const reply = await socket.timeout(15000).emitWithAck('api.call', {
                    cmd: satellite ? 'get-satellite' : 'get-scheduled-observations',
                    data: satellite ? Number(dialog.id) : {observation_id: dialog.id},
                });
                const data = reply?.data;
                if (!reply?.success || (satellite ? String(data?.details?.norad_id) : String(data?.id)) !== dialog.id) {
                    throw new Error('Resource unavailable');
                }
                if (!disposed) setResult({data, error: null});
            } catch {
                if (!disposed) setResult({data: null, error: t(satellite ? 'satellites:satellite_database.failed_load' : 'error')});
            }
        };
        void load();
        // Back, Forward and rapid selections invalidate the previous request.
        return () => { disposed = true; };
    }, [socket, dialog.id, satellite, isNew, t]);

    if (!isNew && !result.data) return active ? <DialogLoadState error={result.error} onClose={navigation.close} /> : null;
    if (satellite) return <SatelliteInfoDialog {...seed} routed open={active} onClose={navigation.close}
        satelliteData={{...result.data.details, position: result.data.position, transmitters: result.data.transmitters || []}}
        onUpdated={data => { setResult({data, error: null}); seed.onUpdated?.(data); }}
        loading={false} livePosition={livePosition || seed.livePosition} />;
    const observation = isNew ? seed.observation || null : result.data;
    if (dialog.view === 'results') return <ObservationDataDialog routed open={active} observation={observation} onClose={navigation.close} />;
    // Keep editors mounted behind child routes. Their dialog visibility may
    // change, but their draft and initialization state must survive Back.
    return <ObservationFormDialog routeOpen routeActive={active} routeObservation={observation} onRouteClose={navigation.close} />;
}

export default function RouteDialogHost() {
    const navigation = useDialogNavigation();
    if (!navigation) return null;
    if (!navigation.dialogs) return <DialogLoadState error="404" onClose={navigation.close} />;
    return <React.Suspense fallback={<DialogLoadState onClose={navigation.close} />}>{navigation.dialogs.map((dialog, index) => ['satellites', 'observations'].includes(dialog.type)
        ? <ResourceDialog key={`${index}:${dialog.type}:${dialog.id}:${dialog.view || ''}`} dialog={dialog}
            seed={navigation.seed(index)} active={index === navigation.dialogs.length - 1} /> : null)}</React.Suspense>;
}
