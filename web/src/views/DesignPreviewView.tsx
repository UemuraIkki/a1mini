import { Asterisk, Axis3D, Camera, CirclePause, Fan, Thermometer, Timer } from 'lucide-react';
import type { Theme } from '../App';
import { PageTitle } from '../ui';

function Schematic() {
  return (
    <div className="mock-schematic" aria-hidden="true">
      <i className="gantry" />
      <i className="head" />
      <i className="build-plate" />
      <i className="print-line" />
    </div>
  );
}

export function DesignPreviewView({ theme, onTheme }: { theme: Theme; onTheme: (theme: Theme) => void }) {
  return (
    <>
      <PageTitle title="Design Preview">Compare console theme and layout directions against the same print state</PageTitle>
      <div className="design-comparison">
        <article className="design-card">
          <h2>Precision Lab Light</h2>
          <div className="mockup mock-light" aria-label="Precision Lab Light mockup">
            <div className="mock-light-title"><Axis3D size={17} /> A1Bench <span>● MOCK</span></div>
            <div className="mock-light-body">
              <div>
                <Schematic />
                <div className="mock-caption"><Camera size={12} /> BUILD PLATE</div>
              </div>
              <div className="mock-light-telemetry">
                <small>Nozzle</small><b>218°</b>
                <small>Bed</small><b>60°</b>
              </div>
            </div>
            <div className="mock-light-progress">
              <span>Wave vase</span>
              <span>63%</span>
              <progress value={63} max={100} />
            </div>
          </div>
          <p>Warm stone chassis with crisp 1px dividers, wide build plate feed, and tabular thermal readouts.</p>
          <button type="button" className="button" disabled={theme === 'light'} onClick={() => onTheme('light')}>
            {theme === 'light' ? 'Active' : 'Apply Light'}
          </button>
        </article>
        <article className="design-card">
          <h2>Workshop Graphite Dark</h2>
          <div className="mockup mock-dark" aria-label="Workshop Graphite Dark mockup">
            <div className="mock-dark-rail">
              <Asterisk size={22} />
              <span>A1<br />BENCH</span>
              <Thermometer size={15} />
              <Fan size={15} />
            </div>
            <div className="mock-dark-body">
              <div className="mock-dark-top"><span>PRINT ACTIVE</span><span>01 / 01</span></div>
              <strong>63<span>%</span></strong>
              <div className="mock-dark-tracks" aria-hidden="true"><i /><i /><i /></div>
              <dl>
                <div><dt>NOZZLE</dt><dd>218 °C</dd></div>
                <div><dt>BED</dt><dd>60 °C</dd></div>
              </dl>
            </div>
          </div>
          <p>Low-glare graphite chassis with monochrome instrumentation rail and centered progress metric.</p>
          <button type="button" className="button" disabled={theme === 'dark'} onClick={() => onTheme('dark')}>
            {theme === 'dark' ? 'Active' : 'Apply Graphite'}
          </button>
        </article>
        <article className="design-card">
          <h2>Compact Pocket Console</h2>
          <div className="mockup mock-pocket" aria-label="Compact Pocket Console mockup">
            <div className="mock-pocket-readout">
              <strong>Printing</strong>
              <b>63%</b>
              <div><Timer size={13} /> 24 min</div>
            </div>
            <div className="mock-pocket-keys" aria-hidden="true">
              <span><CirclePause size={15} />Pause</span>
              <span><Camera size={15} />Camera</span>
              <span><Thermometer size={15} />218° / 60°</span>
              <span><Fan size={15} />Standard</span>
            </div>
          </div>
          <p>One-handed tactile layout pairing a dominant status strip with four primary hardware pads.</p>
        </article>
      </div>
    </>
  );
}
