import React from 'react';
import {Alert, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle} from '@mui/material';
import {useTranslation} from 'react-i18next';
import CapsButton from './capsbutton.jsx';

export default function DialogLoadState({error, onClose}) {
    const {t} = useTranslation('common');
    return <Dialog open onClose={onClose} fullWidth maxWidth="sm">
        <DialogTitle>{t(error ? 'error' : 'loading')}</DialogTitle>
        <DialogContent>{error ? <Alert severity="error">{error}</Alert> : <CircularProgress aria-label={t('loading')} />}</DialogContent>
        <DialogActions><CapsButton onClick={onClose}>{t('close')}</CapsButton></DialogActions>
    </Dialog>;
}
