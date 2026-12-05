import { ArrowDown, ArrowUp, Plus, X } from 'lucide-react';
import { useState } from 'react';
import type { JsonObject, JsonSchema, JsonValue, ProcessorDefinition, ProcessorStep } from '../types';
import { Toggle } from '../ui';

export type PipelineStep = ProcessorStep & { key: string };

export function initializeSteps(steps: ProcessorStep[]): PipelineStep[] {
  return steps.map((step) => ({ ...step, key: stepKey() }));
}

let sequence = 0;
function stepKey() {
  sequence += 1;
  return String(sequence);
}

function JsonParam({
  label,
  description,
  value,
  onChange,
}: {
  label: string;
  description?: string;
  value: JsonValue | undefined;
  onChange: (value: JsonValue | undefined) => void;
}) {
  const [text, setText] = useState(() => (value === undefined ? '' : JSON.stringify(value, null, 2)));
  const [invalid, setInvalid] = useState(false);
  return (
    <label>
      {label}
      {description && <small className="muted">{description}</small>}
      <textarea
        rows={3}
        className="mono"
        value={text}
        placeholder="JSON"
        aria-invalid={invalid}
        onChange={(event) => {
          const raw = event.target.value;
          setText(raw);
          try {
            onChange(raw.trim() ? (JSON.parse(raw) as JsonValue) : undefined);
            event.target.setCustomValidity('');
            setInvalid(false);
          } catch {
            event.target.setCustomValidity('Enter valid JSON.');
            setInvalid(true);
          }
        }}
      />
      {invalid && <small className="text-error">Enter valid JSON.</small>}
    </label>
  );
}

function SchemaField({
  name,
  schema,
  value,
  onChange,
}: {
  name: string;
  schema: JsonSchema;
  value: JsonValue | undefined;
  onChange: (value: JsonValue | undefined) => void;
}) {
  const effective = value ?? schema.default;
  const variant = schema.anyOf?.find((entry) => entry.type !== 'null') ?? schema;
  const label = schema.title ?? name;
  const choices = variant.enum;
  if (variant.type === 'boolean') {
    return (
      <Toggle detail={schema.description} checked={effective === true} onChange={onChange}>
        {label}
      </Toggle>
    );
  }
  if (choices) {
    const activeChoice = choices.findIndex((choice) => Object.is(choice, effective));
    return (
      <label>
        {label}
        <select
          value={activeChoice < 0 ? '' : activeChoice}
          onChange={(event) => onChange(event.target.value === '' ? undefined : choices[Number(event.target.value)])}
        >
          <option value="">Default</option>
          {choices.map((choice, index) => (
            <option value={index} key={index}>{String(choice)}</option>
          ))}
        </select>
      </label>
    );
  }
  if (variant.type === 'integer' || variant.type === 'number') {
    return (
      <label>
        {label}
        {schema.description && <small className="muted">{schema.description}</small>}
        <input
          type="number"
          value={typeof value === 'number' ? value : ''}
          placeholder={typeof schema.default === 'number' ? String(schema.default) : undefined}
          min={variant.minimum ?? (variant.type === 'integer' && variant.exclusiveMinimum !== undefined ? variant.exclusiveMinimum + 1 : undefined)}
          max={variant.maximum ?? (variant.type === 'integer' && variant.exclusiveMaximum !== undefined ? variant.exclusiveMaximum - 1 : undefined)}
          step={variant.type === 'integer' ? '1' : 'any'}
          onChange={(event) => onChange(event.target.value === '' ? undefined : event.target.valueAsNumber)}
        />
      </label>
    );
  }
  if (variant.type === 'string') {
    return (
      <label>
        {label}
        {schema.description && <small className="muted">{schema.description}</small>}
        <input value={typeof effective === 'string' ? effective : ''} onChange={(event) => onChange(event.target.value)} />
      </label>
    );
  }
  return <JsonParam label={label} description={schema.description} value={effective} onChange={onChange} />;
}

export function ProcessorPipeline({
  definitions,
  steps,
  onChange,
}: {
  definitions: ProcessorDefinition[];
  steps: PipelineStep[];
  onChange: (steps: PipelineStep[]) => void;
}) {
  const [selected, setSelected] = useState('');
  const add = () => {
    if (selected) onChange([...steps, { name: selected, enabled: true, params: {}, key: stepKey() }]);
  };

  const replace = (index: number, step: PipelineStep) =>
    onChange(steps.map((item, position) => (position === index ? step : item)));
  const move = (index: number, distance: number) => {
    const next = [...steps];
    const destination = index + distance;
    [next[index], next[destination]] = [next[destination], next[index]];
    onChange(next);
  };

  return (
    <div className="pipeline">
      <div className="inline-fields">
        <select aria-label="Select processor to add" value={selected} onChange={(event) => setSelected(event.target.value)}>
          <option value="">Select processor…</option>
          {definitions.map((definition) => (
            <option key={definition.name} value={definition.name}>{definition.label}</option>
          ))}
        </select>
        <button className="button" type="button" disabled={!selected} onClick={add}>
          <Plus size={15} /> Add
        </button>
      </div>
      {steps.length === 0 && <p className="muted">No processors configured.</p>}
      <ol className="pipeline-list">
        {steps.map((step, index) => {
          const definition = definitions.find((item) => item.name === step.name);
          const fields = definition?.param_schema.properties;
          return (
            <li className="pipeline-item" key={step.key}>
              <div className="pipeline-heading">
                <strong>{index + 1}. {definition?.label ?? step.name}</strong>
                <div className="pipeline-actions">
                  <button
                    className="icon-button"
                    type="button"
                    title="Move up"
                    aria-label={`Move ${step.name} up`}
                    disabled={index === 0}
                    onClick={() => move(index, -1)}
                  >
                    <ArrowUp size={15} />
                  </button>
                  <button
                    className="icon-button"
                    type="button"
                    title="Move down"
                    aria-label={`Move ${step.name} down`}
                    disabled={index + 1 === steps.length}
                    onClick={() => move(index, 1)}
                  >
                    <ArrowDown size={15} />
                  </button>
                  <button
                    className="icon-button"
                    type="button"
                    title="Remove"
                    aria-label={`Remove ${step.name}`}
                    onClick={() => onChange(steps.filter((item) => item.key !== step.key))}
                  >
                    <X size={15} />
                  </button>
                </div>
              </div>
              {definition?.description && <p className="muted">{definition.description}</p>}
              <Toggle checked={step.enabled} onChange={(enabled) => replace(index, { ...step, enabled })}>
                Enabled
              </Toggle>
              <fieldset disabled={!step.enabled} className="form-grid">
                {fields &&
                  Object.entries(fields).map(([key, schema]) => (
                    <SchemaField
                      key={key}
                      name={key}
                      schema={schema}
                      value={step.params[key]}
                      onChange={(value) => {
                        const params = { ...step.params };
                        if (value === undefined) delete params[key];
                        else params[key] = value;
                        replace(index, { ...step, params });
                      }}
                    />
                  ))}
                {!fields && (
                  <JsonParam
                    label="Parameters"
                    value={step.params}
                    onChange={(params) => {
                      if (params !== undefined && (!params || Array.isArray(params) || typeof params !== 'object')) {
                        throw new Error('Expected a JSON object');
                      }
                      replace(index, { ...step, params: (params ?? {}) as JsonObject });
                    }}
                  />
                )}
              </fieldset>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
