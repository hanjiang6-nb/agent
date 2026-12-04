import { reactive } from "vue";
export const draft = reactive({
  title: "",
  goal: "",
});
// A request identity survives route changes, but never stores credentials or a business payload on disk.
export const pendingCreate = { key: "", payload: "", uncertain: false };
