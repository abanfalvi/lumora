import * as Select from "@radix-ui/react-select";
import { Check, ChevronDown } from "lucide-react";

interface Props {
  value: string;
  onChange: (value: string) => void;
  /** Values must not be empty; an empty `value` shows the placeholder. */
  options: { value: string; label: string; disabled?: boolean }[];
  placeholder?: string;
  disabled?: boolean;
  "aria-label"?: string;
}

/** The app's dropdown: use it instead of a native <select>. */
export function Dropdown({ value, onChange, options, placeholder, disabled, ...aria }: Props) {
  return (
    <Select.Root value={value} onValueChange={onChange} disabled={disabled}>
      <Select.Trigger className="dropdown-trigger" {...aria}>
        <span>
          <Select.Value placeholder={placeholder} />
        </span>
        <ChevronDown size={14} className="dropdown-chevron muted" />
      </Select.Trigger>
      <DropdownList options={options} />
    </Select.Root>
  );
}

export function DropdownList({ options }: Pick<Props, "options">) {
  return (
    <Select.Portal>
      <Select.Content className="dropdown-menu" position="popper" sideOffset={6} align="start">
        <Select.Viewport>
          {options.map((option) => (
            <Select.Item key={option.value} value={option.value} disabled={option.disabled} className="dropdown-item">
              <Select.ItemText>{option.label}</Select.ItemText>
              <Select.ItemIndicator>
                <Check size={16} />
              </Select.ItemIndicator>
            </Select.Item>
          ))}
        </Select.Viewport>
      </Select.Content>
    </Select.Portal>
  );
}
