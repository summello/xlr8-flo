import Tag from "./Tag";
import { TAG_SWATCHES, swatchLabel, type TagSwatch } from "./swatches";

type Props = {
  legend: string;
  name: string;
  value: TagSwatch | undefined;
  onChange: (swatch: TagSwatch) => void;
};

export default function SwatchPicker({ legend, name, value, onChange }: Props) {
  return (
    <fieldset className="swatch-picker">
      <legend>{legend}</legend>
      <div className="swatch-picker-options">
        {TAG_SWATCHES.map((swatch) => (
          <label className="swatch-option" key={swatch}>
            <input type="radio" name={name} value={swatch} checked={value === swatch} onChange={() => onChange(swatch)} />
            <Tag name={swatchLabel(swatch)} swatch={swatch} />
          </label>
        ))}
      </div>
    </fieldset>
  );
}
