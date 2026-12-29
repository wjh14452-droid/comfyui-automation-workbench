<script setup lang="ts">
import {onMounted,onBeforeUnmount,ref} from 'vue';
const emit=defineEmits<{(event:'more'):void}>();
const trigger=ref<HTMLButtonElement>();
let observer:IntersectionObserver|undefined;
onMounted(()=>{
 if(!trigger.value||!('IntersectionObserver' in window))return;
 observer=new IntersectionObserver(entries=>{
   if(trigger.value&&entries.some(e=>e.isIntersecting))emit('more');
 },{rootMargin:'240px 0px'});
 observer.observe(trigger.value);
});
onBeforeUnmount(()=>observer?.disconnect());
</script>
<template>
 <button type="button" class="ghost load-more-rows" ref="trigger" @click="emit('more')">继续加载</button>
</template>
<style scoped>
.load-more-rows{width:100%;margin:10px 0}
</style>
