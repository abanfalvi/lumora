import * as Select from "@radix-ui/react-select";
import { ChevronDown, Clock } from "lucide-react";
import { DropdownList } from "./Dropdown";

const STEPS = Array.from({ length: 96 }, (_, i) => {
  const time = `${String(Math.floor(i / 4)).padStart(2, "0")}:${String((i % 4) * 15).padStart(2, "0")}`;
  return { value: time, label: time };
});

export const TIME_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/;

/** A 24-hour time: type any minute, or pick a quarter hour from the list. */
export function TimeField({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return (
    <div className="time-field">
      <Clock size={16} className="muted" />
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onBlur={() => /^\d:/.test(value) && onChange(`0${value}`)}
        placeholder="HH:MM"
        maxLength={5}
        aria-label="Time"
        aria-invalid={!TIME_PATTERN.test(value)}
      />
      <Select.Root value={value} onValueChange={onChange}>
        <Select.Trigger className="dropdown-trigger" aria-label="Pick a time">
          <ChevronDown size={14} className="dropdown-chevron muted" />
        </Select.Trigger>
        <DropdownList options={STEPS} />
      </Select.Root>
    </div>
  );
}
