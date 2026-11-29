import { useApi } from '@hangyul/auth';
import { errorText, i18next, loadNamespaces, useTranslation } from '@hangyul/i18n';
import { AppText, Button, LanguagePicker, ListGroup, ListItem, Screen, SectionTitle, SignOutSection, useFormat } from '@hangyul/mobile-ui';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { router } from 'expo-router';
import { Bell, CreditCard, Trash2, UserRound } from 'lucide-react-native';
import { useEffect, useState } from 'react';
import { Alert, View } from 'react-native';

/**
 * Store requirement (Apple 5.1.1(v), Google Play account deletion): a student who created an account can start its
 * deletion **inside the app**. Same server flow as the web Settings (`POST /me/data-requests {kind: DELETE}`) — the
 * request is recorded with its 10-day due date and handled by Hangyul; nothing is a hidden support e-mail.
 */
function DeleteAccount() {
  const { t } = useTranslation();
  const api = useApi();
  const f = useFormat();
  const qc = useQueryClient();
  const [ready, setReady] = useState(i18next.hasLoadedNamespace('student'));
  useEffect(() => { if (!ready) void loadNamespaces(i18next, i18next.language, ['student']).finally(() => setReady(true)); }, [ready]);
  const q = useQuery({ queryKey: ['data-requests'], queryFn: () => api.me.dataRequests() });
  const m = useMutation({
    mutationFn: () => api.me.dataRequest('DELETE'),
    onSuccess: (r) => { void qc.invalidateQueries({ queryKey: ['data-requests'] }); Alert.alert(t('student:settings.data.done.DELETE', { date: f.date(r.due_at) })); },
    onError: (e) => Alert.alert(errorText(e)),
  });
  if (!ready) return null;
  const pending = (q.data ?? []).find((r) => r.kind === 'DELETE' && (r.status === 'RECEIVED' || r.status === 'IN_REVIEW'));
  const ask = () => Alert.alert(t('student:settings.data.confirmTitle'), t('student:settings.data.confirmText'), [
    { text: t('common:actions.cancel'), style: 'cancel' },
    { text: t('student:settings.data.confirm'), style: 'destructive', onPress: () => m.mutate() },
  ]);
  return (
    <View style={{ gap: 8 }}>
      <SectionTitle title={t('student:settings.data.title')} />
      <AppText variant="caption">{t('student:settings.data.subtitle')}</AppText>
      {pending ? (
        <AppText variant="body">{`${t('student:settings.data.kind.DELETE')} · ${t(`student:settings.data.status.${pending.status}`)} · ${t('student:settings.data.due', { date: f.date(pending.due_at) })}`}</AppText>
      ) : (
        <Button label={t('student:settings.data.delete')} icon={Trash2} variant="secondary" loading={m.isPending} onPress={ask} />
      )}
    </View>
  );
}

/**
 * **설정** (V17, brief §36).
 *
 * Language, notifications, and signing out — the three things a student changes about the app rather than
 * about their application. It is deliberately short: the settings a student would expect to find here and
 * which only the web can change (profile fields, notification channels per event, plan) are **links to
 * where they live**, not duplicated forms. A second editor for the same field is a second answer to the
 * question of what the field is.
 */
export default function SettingsScreen() {
  const { t } = useTranslation();
  return (
    <Screen>
      <LanguagePicker surface="student" presentation="sheet" />

      <View style={{ gap: 8 }}>
        <SectionTitle title={t('mobile:settings.elsewhere')} />
        <ListGroup>
          <ListItem icon={Bell} title={t('common:nav.notifications')} subtitle={t('mobile:settings.notificationsHint')}
            onPress={() => router.push('/notifications')} />
          <ListItem icon={UserRound} title={t('common:nav.profile')} subtitle={t('v3.profile.editOnWeb')}
            onPress={() => router.push('/profile')} />
          <ListItem icon={CreditCard} title={t('mobile:more.plan')} onPress={() => router.push('/services')} />
        </ListGroup>
      </View>

      <DeleteAccount />

      {/* SignOutSection already prints the version; a second line said it twice. */}
      <SignOutSection />
    </Screen>
  );
}
