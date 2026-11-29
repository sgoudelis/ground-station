import React from 'react';
import { useDispatch, useSelector } from 'react-redux';
import {useDialogLauncher} from '../common/dialog-navigation.jsx';
import {setDialogOpen} from './scheduler-slice.jsx';
import ObservationFormDialog from './observation-form-dialog.jsx';
import MonitoredSatelliteDialog from './monitored-satellite-dialog.jsx';

const MemoizedObservationFormDialog = React.memo(ObservationFormDialog);
const MemoizedMonitoredSatelliteDialog = React.memo(MonitoredSatelliteDialog);

function DialogSlot({ open, Component }) {
    const [closing, setClosing] = React.useState(false);
    React.useEffect(() => {
        if (open) setClosing(true);
    }, [open]);
    const handleExited = React.useCallback(() => {
        if (!open) setClosing(false);
    }, [open]);

    // Let MUI finish its exit transition before discarding the form state.
    return open || closing ? <Component onExited={handleExited} /> : null;
}

// These forms are available from every page, but their large render trees only
// need to exist while the corresponding dialog is open.
const SchedulerDialogHost = React.memo(function SchedulerDialogHost() {
    const observationOpen = useSelector((state) => Boolean(state.scheduler?.dialogOpen));
    const observation = useSelector(state => state.scheduler?.selectedObservation);
    const dispatch = useDispatch();
    const launched = useDialogLauncher({open: observationOpen, type: 'observations', id: observation?.id || 'new',
        props: {observation}, onClose: () => dispatch(setDialogOpen(false))});
    const monitoredOpen = useSelector((state) => Boolean(state.scheduler?.monitoredSatelliteDialogOpen));

    return (
        <>
            <DialogSlot open={observationOpen && !launched} Component={MemoizedObservationFormDialog} />
            <DialogSlot open={monitoredOpen} Component={MemoizedMonitoredSatelliteDialog} />
        </>
    );
});

export default SchedulerDialogHost;
