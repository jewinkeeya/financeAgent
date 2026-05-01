export const e2eUsers = {
  departmentHead: {
    role: "department_head",
    sessionId: "web:desktop:department-head-session",
  },
  employee: {
    role: "employee",
    sessionId: "web:desktop:employee-session",
  },
  finance: {
    role: "finance",
    sessionId: "web:desktop:finance-session",
  },
} as const;

export type E2ERole = keyof typeof e2eUsers;
