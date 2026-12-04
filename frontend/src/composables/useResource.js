import { ref, shallowRef, onMounted, onBeforeUnmount } from "vue";
export function useResource(loader) {
  const data = shallowRef(null),
    error = shallowRef(null),
    loading = ref(false);
  let controller,
    revision = 0;
  async function refresh() {
    controller?.abort();
    controller = new AbortController();
    const current = ++revision;
    loading.value = true;
    error.value = null;
    try {
      const result = await loader(controller.signal);
      if (current === revision) data.value = result;
    } catch (e) {
      if (current === revision && e.name !== "AbortError") error.value = e;
    } finally {
      if (current === revision) loading.value = false;
    }
  }
  onMounted(refresh);
  onBeforeUnmount(() => {
    revision++;
    controller?.abort();
  });
  return { data, error, loading, refresh };
}
