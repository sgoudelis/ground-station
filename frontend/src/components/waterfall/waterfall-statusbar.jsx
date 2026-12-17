import React, { useState, useEffect } from 'react';
import {humanizeFrequency, humanizeNumber, WaterfallStatusBarPaper} from "../common/common.jsx";
import { Box, useMediaQuery } from '@mui/material';
import { useTheme } from '@mui/material/styles';
import { useTranslation } from 'react-i18next';
import { useSelector } from 'react-redux';
import { formatSdrGain } from '../common/sdr-parameters.js';

const STATUS_UPDATE_MS = 250;

const WaterfallStatusBar = ({isStreaming, eventMetrics, centerFrequency, sampleRate, gain, fftTargetRate}) => {
    const { t } = useTranslation('waterfall');
    const device = useSelector((state) =>
        state.sdrs?.sdrs?.find((sdr) => sdr.id === state.waterfall?.selectedSDRId));
    const [transformData, setTransformData] = useState(null);
    const [metrics, setMetrics] = useState(() => ({ ...eventMetrics.current }));
    const theme = useTheme();
    const isCompact = useMediaQuery(theme.breakpoints.down('lg'));
    const fftRate = isStreaming
        ? `${humanizeNumber(metrics.fftUpdatesPerSecond)}${fftTargetRate ? ` / ${fftTargetRate}` : ''}`
        : '-';

    // Sample ref-based metrics into local state: worker updates must refresh
    // the status bar without re-rendering the entire waterfall for each FFT.
    useEffect(() => {
        if (!isStreaming) {
            setTransformData(null);
            return;
        }

        const updateStatus = () => {
            const nextMetrics = eventMetrics.current;
            setMetrics(previous => {
                if (
                    previous.fftUpdatesPerSecond === nextMetrics.fftUpdatesPerSecond &&
                    previous.renderWaterfallPerSecond === nextMetrics.renderWaterfallPerSecond &&
                    previous.binsPerSecond === nextMetrics.binsPerSecond
                ) {
                    return previous;
                }
                return { ...nextMetrics };
            });

            if (!window.getWaterfallTransform) return;
            const nextTransform = window.getWaterfallTransform();
            setTransformData(prevTransform => {
                if (!nextTransform) return prevTransform;
                if (
                    prevTransform &&
                    prevTransform.scale === nextTransform.scale &&
                    prevTransform.startFreq === nextTransform.startFreq &&
                    prevTransform.endFreq === nextTransform.endFreq &&
                    prevTransform.visibleBandwidth === nextTransform.visibleBandwidth
                ) {
                    return prevTransform;
                }
                return nextTransform;
            });
        };

        updateStatus();

        // Status data is displayed at this fixed cadence, so avoid a
        // requestAnimationFrame callback on every frame while streaming.
        const intervalId = setInterval(() => {
            if (!document.hidden) {
                updateStatus();
            }
        }, STATUS_UPDATE_MS);

        return () => clearInterval(intervalId);
    }, [isStreaming, eventMetrics]);

    return (
        <WaterfallStatusBarPaper>
            <Box
                sx={{
                    display: 'flex',
                    flexWrap: 'nowrap',
                    alignItems: 'center',
                    gap: 0.5,
                    fontSize: '0.75rem',
                    fontFamily: 'monospace',
                    color: 'text.secondary',
                    width: '100%',
                    minWidth: 0,
                    overflowX: 'hidden',
                    overflowY: 'hidden',
                    whiteSpace: 'nowrap',
                }}
            >
                <Box sx={{ display: 'flex', gap: 0.5, flex: '0 0 auto' }}>
                    {isCompact ? (
                        <>
                            <Box component="span" sx={{ fontWeight: 500, display: 'inline-block', minWidth: '4ch', textAlign: 'right' }}>{isStreaming ? metrics.renderWaterfallPerSecond : '-'}</Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span" sx={{ fontWeight: 500, display: 'inline-block', minWidth: '4ch', textAlign: 'right' }}>{fftRate}</Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span" sx={{ fontWeight: 500, display: 'inline-block', minWidth: '4ch', textAlign: 'right' }}>{isStreaming ? humanizeNumber(metrics.binsPerSecond) : '-'}</Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming ? humanizeFrequency(centerFrequency) : '-'}</Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming ? humanizeFrequency(sampleRate) : '-'}</Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming ? formatSdrGain(device, gain) : '-'}</Box>
                        </>
                    ) : (
                        <>
                            <Box component="span">{t('waterfall_statusbar.fps', { defaultValue: 'FPS:' })} <Box component="span" sx={{ fontWeight: 500, display: 'inline-block', minWidth: '4ch', textAlign: 'right' }}>{isStreaming ? metrics.renderWaterfallPerSecond : '-'}</Box></Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span">{t('waterfall_statusbar.ffts_s', { defaultValue: 'FFTs/s:' })} <Box component="span" sx={{ fontWeight: 500, display: 'inline-block', minWidth: '4ch', textAlign: 'right' }}>{fftRate}</Box></Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span">bins/s: <Box component="span" sx={{ fontWeight: 500, display: 'inline-block', minWidth: '4ch', textAlign: 'right' }}>{isStreaming ? humanizeNumber(metrics.binsPerSecond) : '-'}</Box></Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span">f: <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming ? humanizeFrequency(centerFrequency) : '-'}</Box></Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span">sr: <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming ? humanizeFrequency(sampleRate) : '-'}</Box></Box>
                            <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                            <Box component="span">g: <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming ? formatSdrGain(device, gain) : '-'}</Box></Box>
                        </>
                    )}
                </Box>
                <Box sx={{ display: { xs: 'none', xl: 'flex' }, gap: 0.5, marginLeft: 'auto', flex: '0 0 auto' }}>
                    <Box component="span">zoom: <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming && transformData ? `${transformData.scale.toFixed(1)}x` : '-'}</Box></Box>
                    <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                    <Box component="span">view: <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming && transformData ? `${humanizeFrequency(transformData.startFreq)} - ${humanizeFrequency(transformData.endFreq)}` : '-'}</Box></Box>
                    <Box component="span" sx={{ opacity: 0.6 }}>•</Box>
                    <Box component="span">bw: <Box component="span" sx={{ fontWeight: 500 }}>{isStreaming && transformData ? humanizeFrequency(transformData.visibleBandwidth) : '-'}</Box></Box>
                </Box>
            </Box>
        </WaterfallStatusBarPaper>
    );
};
export default WaterfallStatusBar;
