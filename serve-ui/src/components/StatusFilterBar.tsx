export interface StatusFilterOption {
  value: string;
  label: string;
}

export function StatusFilterBar({
  value,
  options,
  onChange,
}: {
  value: string;
  options: StatusFilterOption[];
  onChange: (value: string) => void;
}) {
  return (
    <div className="status-filter-bar" role="tablist">
      {options.map(option => (
        <button
          key={option.value}
          type="button"
          className={value === option.value ? "active" : ""}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
