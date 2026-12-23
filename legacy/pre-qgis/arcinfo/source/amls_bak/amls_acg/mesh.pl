while(<>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$total{$fld[0]}=$total{$fld[0]}+$fld[2];
	if($fld[1] == 110 or $fld[1] == 150){
		$wat{$fld[0]}=$wat{$fld[0]}+$fld[2];
	}
	if($fld[1] == 50 or $fld[1] == 60 or $fld[1] == 140){
		$nat{$fld[0]}=$nat{$fld[0]}+$fld[2];
	}
}
foreach $key (sort(keys(%total))){
	$lnd_r=(($total{$key}-$wat{$key})/$total{$key})*100;
	$nat_r=($nat{$key}/$total{$key})*100;
	$line=sprintf("%s,%.1f,%.1f",$key,$lnd_r,$nat_r);
	print "$line\n";
}
